"""A statement line is read in time linear in its length.

An imported statement's text is parsed in the web process, and one line
can be as long as the extracted text allows. Two pattern shapes there
backtracked on a long run of blanks: the "(continued)" / ":" tail after
a section heading (three adjacent whitespace runs, cubic) and the card
"payment - thank you" wording (two runs around an optional dash,
quadratic). Both are linear now, and every verdict they gave is kept.
"""
import time
import unittest

from oikonome.sync import pdfimport as P

HEADS = (P._BANK_OUT_HEAD_RE, P._BANK_IN_HEAD_RE, P._INV_OUT_HEAD_RE,
         P._INV_IN_HEAD_RE, P._BOTH_HEAD_RE)


class HeadingPatternsAreLinear(unittest.TestCase):
    def test_a_long_blank_run_after_a_heading_word_returns_at_once(self):
        for pat in HEADS:
            for word in ("withdrawals", "deposits", "activity",
                         "contributions", "checks continued"):
                s = word + " " * 4096 + "#"
                t0 = time.perf_counter()
                pat.match(s)
                took = time.perf_counter() - t0
                self.assertLess(took, 0.5, f"{pat.pattern[:30]} {took:.2f}s")


class HeadingVerdictsUnchanged(unittest.TestCase):
    CASES = [
        (P._BANK_OUT_HEAD_RE, "Withdrawals", True),
        (P._BANK_OUT_HEAD_RE, "Withdrawals:", True),
        (P._BANK_OUT_HEAD_RE, "Withdrawals :  ", True),
        (P._BANK_OUT_HEAD_RE, "Checks Paid (continued)", True),
        (P._BANK_OUT_HEAD_RE, "Checks Paid ( continued ) :", True),
        (P._BANK_OUT_HEAD_RE, "Electronic Withdrawals - continued", True),
        (P._BANK_OUT_HEAD_RE, "Electronic Withdrawals -continued:", True),
        (P._BANK_OUT_HEAD_RE, "Service fees continued", True),
        (P._BANK_OUT_HEAD_RE, "Withdrawals continuedx", False),
        (P._BANK_OUT_HEAD_RE, "Withdrawals: more", False),
        (P._BANK_OUT_HEAD_RE, "Withdrawals ::", False),
        (P._BANK_OUT_HEAD_RE, "Withdrawals continued continued", False),
        (P._BANK_IN_HEAD_RE, "DEPOSITS AND ADDITIONS (continued)", True),
        (P._BANK_IN_HEAD_RE, "Deposits and Additions 3", False),
        (P._BANK_IN_HEAD_RE, "  Other credits:", True),
        (P._INV_OUT_HEAD_RE, "Withdrawals and Distributions", True),
        (P._INV_IN_HEAD_RE, "Contributions (continued):", True),
        (P._BOTH_HEAD_RE, "Account Activity Details", True),
        (P._BOTH_HEAD_RE, "Transactions -", False),
        (P._BOTH_HEAD_RE, "Transactions - continued", True),
    ]

    def test_each_verdict(self):
        for pat, text, want in self.CASES:
            with self.subTest(text=text):
                self.assertIs(bool(pat.match(text)), want)


class CardPaymentWordingIsLinear(unittest.TestCase):
    def test_a_long_blank_run_after_payment_returns_at_once(self):
        s = "payment" + " " * 200_000 + "x"
        for pat in (P._CARD_CREDIT_RE, P._CARD_PAYMENT_RE):
            t0 = time.perf_counter()
            pat.search(s)
            took = time.perf_counter() - t0
            self.assertLess(took, 0.5, f"{took:.2f}s")

    def test_a_long_card_line_signs_at_once(self):
        desc = "payment" + " " * 200_000 + "x"
        t0 = time.perf_counter()
        P._resolve_sign("card", desc, 10.0, None)
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_thank_you_verdicts_unchanged(self):
        for text, want in (("PAYMENT - THANK YOU", True),
                           ("Payment-Thank you", True),
                           ("paymentthankyou", True),
                           ("Payment   \u2014   thank   you", True),
                           ("payment -- thank you", False),
                           ("payment x thank you", False),
                           ("Thank you for your payment", True),
                           ("Example payment corp", False)):
            with self.subTest(text=text):
                self.assertIs(bool(P._CARD_PAYMENT_RE.search(text)), want)
                self.assertIs(bool(P._CARD_CREDIT_RE.search(text)), want)


if __name__ == "__main__":
    unittest.main()
