"""A loan's stored term is read at once, whatever its length.

A restored archive can put any text in a loan's `loan_term`, and a
pattern that rescans a long run of digits from every one of them holds
the interpreter for every household the process serves.
"""
import time
import unittest

from oikonome.engine import debt

LONG = "1" * 200_000
QUICK = 0.5


class LoanTermText(unittest.TestCase):
    def _timed(self, fn):
        at = time.perf_counter()
        got = fn()
        self.assertLess(time.perf_counter() - at, QUICK)
        return got

    def test_a_long_run_of_digits_is_no_term(self):
        # short enough that the slow reading ends, long enough to be seen
        for n in (6_000, len(LONG)):
            raw = {"origination_date": "2021-02-01", "loan_term": LONG[:n],
                   "origination_principal_amount": 150000}
            self.assertIsNone(self._timed(lambda: debt._last_payment(raw)))
            self.assertIsNone(
                self._timed(lambda: debt._contract_payment(raw, 5.0)))

    def test_a_term_that_is_not_text_is_no_term(self):
        for v in (["15 year"], {"y": 15}, True, None, 10 ** 400):
            raw = {"origination_date": "2021-02-01", "loan_term": v}
            self.assertIsNone(debt._last_payment(raw), type(v))

    def test_the_terms_a_servicer_sends_still_read(self):
        for text, months in (("15 year", 180), ("30 years", 360),
                             ("60 months", 60), ("7.5 yr", 90),
                             ("fixed, 20 Year", 240)):
            got = debt._last_payment(
                {"origination_date": "2021-02-01", "loan_term": text})
            self.assertEqual(got, (2021 * 12 + 1 + months, 1), text)


if __name__ == "__main__":
    unittest.main()
