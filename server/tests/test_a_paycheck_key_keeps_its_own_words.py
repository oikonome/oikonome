"""A paycheck series key reads a bank description with word lists of its
own (specs/w2-wages.md, "Before the W-2: what a series key is made of").

The household's answers are stored by key. The bills matcher owns its own
word lists and tunes them for its own reasons; if the key read those, one
edit there would re-key every series of every household at once and every
stored answer would match nothing. Each released keying is pinned here on
a fixed corpus: a change that alters an old keying fails this file.
"""
import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import budget, paychecks, reporting

from .test_this_years_paychecks_close_the_wage_base import _Household

# (display payer, account, bank description) → (words, released key)
GOLDEN_V1 = (
    (("Invented Payroll", "chk", "INVENTED PAYROLL DIR DEP"),
     "invented payroll", "s8ac75785de3934782156ab7bcc515d1bfbdd8bc8"),
    (("Invented Payroll", "chk", "INVENTED PAYROLL DIR DEP QXZKAB"),
     "invented payroll qxzkab", "s11cf51705b874dbd56e5bd149fc35bf0c4345b26"),
    (("Gusto", "chk", "GUSTO PAY INVENTED MILLS 0412 MARCH"),
     "gusto invented mills", "sf676b26a72877b804656f151895b0aa2e3e200df"),
    (("Acme Works", "sav", "ACME WORK'S PAYROLL PPD ID 12345"),
     "acme works payroll", "sc5edcb9c4c48ee1348bb9b7c7b80ef4e880362f0"),
    (("ATT", "chk", "AT&T"),
     "att", "s4f32e072e6b7426809ecff8755147acc2bccb4a5"),
    (("Cvs", "chk", "CVS PAY"),
     "cvs", "sbb11801da427b0c8d36ffb28b643cfc685175edc"),
    (("Plainfield", "chk", ""),
     "", "s096fc1498cb7e9f3f453e0e96f6b7e26efdcd2da"),
    (("Município", "chk", "SALÁRIO MUNICÍPIO DE ÉVORA"),
     "munic vora", "s6eeb2b052a64f7be03ca5a077f137b9d01dfca81"),
    ((None, None, None),
     "", "s565d240f5343e625ae579a4d45a770f1f02c6368"),
)


class TheReleasedKeyingIsPinnedTests(unittest.TestCase):
    def test_the_first_keying_reads_every_description_as_released(self):
        for (payee, account, name), words, key in GOLDEN_V1:
            with self.subTest(name=name):
                self.assertEqual(paychecks.series_words(name), words)
                self.assertEqual(
                    paychecks.series_key(payee, account, words), key)

    def test_the_bills_word_lists_changing_re_keys_nothing(self):
        stop = budget.STOP_TOKENS | {"payroll", "invented", "mills"}
        filler = budget._SHORT_FILLER | {"at", "cv"}
        with mock.patch.object(budget, "STOP_TOKENS", stop), \
                mock.patch.object(budget, "_SHORT_FILLER", filler), \
                mock.patch.object(reporting, "_MONTH_WORD",
                                  reporting.re.compile(r"\binvented\b")):
            for (payee, account, name), words, key in GOLDEN_V1:
                with self.subTest(name=name):
                    self.assertEqual(paychecks.series_words(name), words)


class AnAnsweredSeriesOutlivesABillsWordChangeTests(_Household):
    def test_an_answered_series_still_counts_after_the_bills_drop_a_word(self):
        """The bills matcher starts ignoring a word the series' description
        carries. The answered pay keeps counting: its key never read the
        bills' lists."""
        self._regular()
        (s,) = self._series()
        self._answer(s["key"], "spouse")
        before = paychecks.received(self.conn, "spouse", 2026,
                                    dt.date(2026, 7, 15))
        self.assertEqual(before["total"], 168_000.0)
        with mock.patch.object(budget, "STOP_TOKENS",
                               budget.STOP_TOKENS | {"payroll"}):
            after = paychecks.received(self.conn, "spouse", 2026,
                                       dt.date(2026, 7, 15))
        self.assertEqual(after["total"], 168_000.0)
        self.assertEqual(after["listed"][0]["answer"], "spouse")


if __name__ == "__main__":
    unittest.main()
