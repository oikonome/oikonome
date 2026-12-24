"""A receipt line that says how the slip was paid is never counted as
something bought, however a till words it; a few things whose names open
the same way (a card reader, a cash box, a tax return prepared) are. When
in doubt the line is a payment: one counted as a purchase doubles the
receipt.

Every line and amount is invented.
"""
import unittest

from oikonome.engine.receipts import is_tender_line, reconcile

PAYMENTS = (
    "VISA 1234", "Visa Tend", "Cash Tend", "Debit Tend", "EBT CARD PAYMENT",
    "Visa approved AID A0000000031010", "VISA CREDIT ****1234",
    "Visa xxxx1234 J CASE", "VISA 4417 R BOOKS", "Mastercard ending in 0099",
    "MASTERCARD CONTACTLESS", "Master Card Sale", "AMEX APPROVED",
    "AMEX CHIP READ", "American Express", "Discover Card",
    "DISCOVER AUTH 02231", "Credit card", "CREDIT CARD SALE",
    "Credit Purchase", "DEBIT CARD PURCHASE", "Debit PIN verified",
    "Debit card holder copy", "Visa cardholder signature", "Visa gift card",
    "Visa US Debit", "Cash", "CASH TENDERED", "Cash back", "Cash received",
    "Change", "Change due", "CHANGE DUE CASH", "TOTAL", "Total USD",
    "TOTAL BOOKS", "TOTAL NUMBER OF ITEMS SOLD", "Total savings",
    "Sub-total before tax", "Balance due", "Balance to pay",
    "Amount tendered", "Tax", "TAX PAPER BAG", "Tax CA 7.25%",
    "Sales tax", "Payment Visa", "online payment",
    "Tender - Store Card",
)
GOODS = (
    "Credit card reader", "Credit card sleeve 3pk", "Debit card holder",
    "Credit card terminal rolls", "Cash box", "Cash box XXL",
    "Cash register paper", "Cash envelopes 12ct", "Change purse",
    "Balance bike", "Balance board", "Discover magazine",
    "Visa photo service", "Visa gift wrap", "Tax return preparation",
    "Tax software", "Total 0% Greek yogurt", "Online course payment",
)


def _slip(total, *lines, charge=None):
    got = reconcile([{"line": i, "description": d, "qty": None, "amount": a}
                     for i, (d, a) in enumerate(lines)],
                    {"total": total}, charge)
    return [ln["description"] for ln in got["lines"] if ln["counted"]]


class PayingIsToldFromGoods(unittest.TestCase):
    def test_how_it_was_paid_is_not_a_purchase(self):
        for d in PAYMENTS:
            with self.subTest(line=d):
                self.assertTrue(is_tender_line(d))

    def test_things_bought_are_counted(self):
        for d in GOODS:
            with self.subTest(line=d):
                self.assertFalse(is_tender_line(d))

    def test_a_payment_line_does_not_double_the_receipt(self):
        for d in PAYMENTS:
            with self.subTest(line=d):
                self.assertEqual(
                    _slip(20.0, ("Soap", 12.0), ("Rope", 8.0), (d, 20.0)),
                    ["Soap", "Rope"])

    def test_a_line_of_the_whole_amount_is_the_payment(self):
        # worded like goods, or like nothing the word list knows
        for d in ("Visa photo", "Paid by card", "Gift card", "Card reader"):
            for total, charge in ((20.0, None), (20.0, 20.0), (17.0, 20.0)):
                with self.subTest(line=d, total=total, charge=charge):
                    self.assertEqual(
                        _slip(total, ("Soap", 12.0), ("Rope", 8.0),
                              (d, 20.0), charge=charge), ["Soap", "Rope"])

    def test_so_is_it_on_a_return_slip(self):
        self.assertEqual(
            _slip(-20.0, ("Soap", -20.0), ("Card refund paid", -20.0)),
            ["Soap"])

    def test_the_only_thing_bought_is_not_taken_for_its_payment(self):
        for d in ("Tax return preparation", "Credit card reader"):
            with self.subTest(line=d):
                self.assertEqual(_slip(300.0, (d, 300.0)), [d])
                self.assertEqual(_slip(300.0, (d, 300.0), ("VISA", 300.0)),
                                 [d])
                # a fee and the coupon that takes it off again
                self.assertEqual(
                    len(_slip(300.0, (d, 300.0), ("Fee", 9.0),
                              ("Coupon", -9.0))), 3)

    def test_goods_that_say_nothing_of_paying_may_equal_the_total(self):
        self.assertEqual(
            _slip(12.0, ("Lunch combo", 12.0), ("Upgrade", 3.0),
                  ("Coupon", -3.0)), ["Lunch combo", "Upgrade", "Coupon"])
        self.assertEqual(_slip(12.0, ("Lunch combo", 12.0), ("Soup", 4.0)),
                         ["Lunch combo", "Soup"])
        self.assertEqual(_slip(45.0, ("Oil change", 45.0), ("Wipers", 9.0)),
                         ["Oil change", "Wipers"])


if __name__ == "__main__":
    unittest.main()
