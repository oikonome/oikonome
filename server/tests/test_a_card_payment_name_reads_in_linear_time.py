"""Whether a name reads as a credit-card payment is decided in linear time.

The test runs on every imported, synced and restored transaction name.
The reference pattern below (`<card word>.*<payment word>` alternations)
backtracks in time quadratic in the name's length when no closing word
follows. The check is one pass per pair, and gives that pattern's verdict
on every name, newlines included.
"""
import random
import re
import time
import unittest

from oikonome.sync import flowmap

_PAY = r"(?:payment|pymt|pmt|autopay|e-?pay(?:ment)?)"
# the reference pattern: the check's verdicts must agree with it
_OLD = re.compile(
    r"("
    r"credit\s*c(?:ar|r)?d.*" + _PAY +
    r"|cardmember"
    r"|(?:amex|american express|discover|visa|mastercard).*" + _PAY +
    r"|\bcard\b.*" + _PAY +
    r"|" + _PAY + r".*\bcard\b"
    r")", re.I)

_TOKENS = ("credit", "card", "crd", "cd", "c", "Card", "CARD", "visa", "amex",
           "american express", "discover", "mastercard", "cardmember",
           "payment", "pymt", "pmt", "autopay", "epay", "e-pay", "epayment",
           "pay", "ment", "x", "web", "debit", "check", " ", "  ", "\n",
           "\t", "-", "#", "1", "_", "é")


class CardPaymentNameIsLinear(unittest.TestCase):
    def test_a_long_name_returns_at_once(self):
        for unit in ("autopay ", "card ", "visa ", "credit card ",
                     "payment ", "cardx "):
            s = unit * (400_000 // len(unit))
            t0 = time.perf_counter()
            flowmap._is_cc_payment_name(s)
            took = time.perf_counter() - t0
            self.assertLess(took, 0.5, f"{unit!r}: {took:.2f}s")

    def test_a_long_name_with_newlines_returns_at_once(self):
        s = ("visa " * 50 + "\n") * 2000
        t0 = time.perf_counter()
        flowmap._is_cc_payment_name(s)
        self.assertLess(time.perf_counter() - t0, 0.5)


class CardPaymentVerdictsUnchanged(unittest.TestCase):
    CASES = ("CHASE CREDIT CRD AUTOPAY", "CARDMEMBER SERV WEB PYMT",
             "AMEX EPAYMENT", "CITY ELECTRIC PAYMENT", "PAYMENT THANK YOU",
             "AUTOPAY TO CARD 1234", "credit card\npayment",
             "credit\ncard payment", "visa\npayment", "payment\ncard",
             "cardpayment", "card-payment", "prepayment card",
             "visaxpmt", "discovery pmt", "e-pay card", "epaycard",
             "autopay cards", "Card ending 1 autopay", "", "card")

    def test_named_cases_agree_with_the_old_pattern(self):
        for s in self.CASES:
            with self.subTest(s=s):
                self.assertIs(flowmap._is_cc_payment_name(s),
                              bool(_OLD.search(s)))

    def test_random_names_agree_with_the_old_pattern(self):
        rng = random.Random(1126)
        for _ in range(40_000):
            s = "".join(rng.choice(_TOKENS)
                        for _ in range(rng.randint(0, 9)))
            self.assertIs(flowmap._is_cc_payment_name(s),
                          bool(_OLD.search(s)), repr(s))


if __name__ == "__main__":
    unittest.main()
