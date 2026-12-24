"""A card payment takes the category a person gives it and still counts
nowhere: the purchases on the card are the spending. So the confirm before
a merchant-wide change, and the report after a bulk one, count it apart
from the transfers that do start counting.

Counted with them, both promised that the payment "starts counting as
spending", and no figure ever moved.
"""
import unittest

from oikonome.engine import budget
from oikonome.web import data

from .util import TODAY, add_txn, make_db, write_config

CARD_PAYMENT = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"


class CardPaymentsAreToldApart(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        for tid, primary, detailed in (
                ("card-1", "LOAN_PAYMENTS", CARD_PAYMENT),
                ("card-2", "GENERAL_SERVICES", CARD_PAYMENT),
                ("sent", "TRANSFER_OUT", None),
                ("bought", "GENERAL_MERCHANDISE", None)):
            add_txn(self.conn, TODAY, 80.0, "NORTHWIND STORE", txn_id=tid,
                    primary=primary)
            self.conn.execute("UPDATE transactions SET category_detailed=%s "
                              "WHERE id=%s", (detailed, tid))

    def _spending(self):
        return {r["id"] for r in self.conn.execute(
            "SELECT t.id FROM transactions t WHERE t.removed = 0 "
            + budget.SPEND_ONLY_SQL).fetchall()}

    def test_the_merchant_wide_preview_counts_what_will_really_count(self):
        for family in (True, False):
            p = data.merchant_category_preview(
                self.conn, "NORTHWIND STORE", "Gifts", family=family)
            self.assertEqual((p["count"], p["flow_rows"],
                              p["card_payments"]), (4, 1, 2))
        self.assertEqual(self._spending(), {"bought"})
        data.set_category(self.conn, "bought", "Gifts", scope="all")
        # the transfer started counting, the card payments did not
        self.assertEqual(self._spending(), {"bought", "sent"})

    def test_a_card_payment_set_by_hand_is_left_alone_and_not_counted(self):
        data.set_category(self.conn, "card-1", "Gifts")
        p = data.merchant_category_preview(self.conn, "NORTHWIND STORE",
                                           "Travel", family=False)
        self.assertEqual((p["card_payments"], p["skipped_override"]), (1, 1))

    def test_a_selection_reports_them_apart_too(self):
        out = data.bulk_apply(self.conn, ["card-1", "card-2", "sent"],
                              "category", "Gifts")
        self.assertEqual((out["applied"], out["flow"], out["card_payments"]),
                         (3, 1, 2))
        self.assertEqual(self._spending(), {"sent", "bought"})


if __name__ == "__main__":
    unittest.main()
