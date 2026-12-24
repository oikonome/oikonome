"""The key of a store-order row is a contract between the instance and
whatever pushes rows by order: both build it from the row's own fields,
and the instance refuses a row whose key says otherwise. One table of
examples holds the formula, the one tolerated legacy spelling of zero, and
the reading of a payment method's last four digits; a client's tests should
read the same table (docs/community-scripts.md, specs/store-orders-by-order.md).
"""
import json
import pathlib
import unittest

from oikonome.engine import store_match
from oikonome.engine.compat import as_date
from oikonome.engine.people import amazon_label
from oikonome.sync import amazon_orders

TABLE = json.loads((pathlib.Path(__file__).parent / "fixtures"
                    / "store_order_keys.json").read_text())


class StoreOrderKeyContractTests(unittest.TestCase):

    def test_key_table(self):
        """The key is account|order|YYYY-MM-DD|C or R|amount, the amount
        from whole cents with two digits. A second spelling anywhere makes
        the same row look new and stores it twice."""
        self.assertGreaterEqual(len(TABLE["keys"]), 8)
        for ex in TABLE["keys"]:
            got = amazon_orders.order_key(
                amazon_label(ex["account"], amazon_orders.DEFAULT_ACCOUNT),
                ex["order_number"], as_date(ex["date"]), ex["is_refund"],
                round(ex["amount"] * 100))
            self.assertEqual(got, ex["key"], ex["case"])

    def test_a_stored_minus_zero_key_equals_zero(self):
        """Keys written before the contract may spell zero as -0.00. They
        are the same key; nothing else about two keys may differ."""
        for ex in TABLE["equal_keys"]:
            self.assertEqual(amazon_orders.keys_equal(ex["a"], ex["b"]),
                             ex["equal"], ex)
            self.assertEqual(amazon_orders.keys_equal(ex["b"], ex["a"]),
                             ex["equal"], ex)

    def test_method_digit_table(self):
        """A method carries a card's last four when it ends in exactly
        four digits. Reading five digits, or digits mid-text, as a card
        would make two rows of one payment look like two cards."""
        for ex in TABLE["methods"]:
            self.assertEqual(amazon_orders.last_four(ex["method"]),
                             ex["last_four"], ex["method"])
        self.assertIsNone(amazon_orders.last_four(None))
        for value in store_match.NOT_ON_A_CARD:
            self.assertIsNone(amazon_orders.last_four(value), value)

    def test_not_on_a_card_table(self):
        """The method texts that mean "not paid by a card" are a closed
        set, and a sender that reads pages writes only texts from it for
        such a payment. The table a sender's tests read is that set
        exactly, so adding or renaming one fails here until both agree."""
        self.assertEqual(sorted(store_match.NOT_ON_A_CARD),
                         TABLE["not_on_a_card"])

    def test_method_contradiction_table(self):
        """Two methods contradict only when they cannot be one payment:
        two different cards, or a card and a store balance. A method that
        names no card contradicts nothing."""
        for ex in TABLE["contradictions"]:
            self.assertEqual(
                amazon_orders.methods_contradict(ex["a"], ex["b"]),
                ex["contradict"], ex)
            self.assertEqual(
                amazon_orders.methods_contradict(ex["b"], ex["a"]),
                ex["contradict"], ex)
        # every store-balance spelling is a balance; the value that only
        # says "not on a card" names no method
        for value in store_match.BALANCE_METHODS:
            self.assertTrue(amazon_orders.methods_contradict(
                value, "Visa - 1234"), value)
        self.assertFalse(amazon_orders.methods_contradict(
            store_match.UNNAMED_NON_CARD, "Visa - 1234"))


if __name__ == "__main__":
    unittest.main()
