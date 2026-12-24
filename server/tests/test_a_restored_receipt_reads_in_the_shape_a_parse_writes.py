"""A restored receipt's reading lands in the shape a parse writes.

The live parse stores a store name, a date, a payee, a memo, a bank and a
check number as text and a check's amount as a number, and both clients
print them as they come. An archive's cell can hold anything: an object
where a name belongs, or text where the amount does, would take down the
screen that lists the receipt."""

import unittest

from oikonome.sync import restore


class TheReadingIsHeldToItsShape(unittest.TestCase):
    TEXT = ("merchant", "date", "payee", "memo", "bank", "check_number")

    def test_a_field_that_is_not_text_is_dropped(self):
        for bad in ({"a": 1}, ["x"], True):
            got = restore._receipt_parsed({k: bad for k in self.TEXT})
            self.assertEqual(got, dict.fromkeys(self.TEXT), bad)

    def test_a_number_where_text_belongs_reads_as_its_text(self):
        got = restore._receipt_parsed({"check_number": 1042, "merchant": 7})
        self.assertEqual(got, {"check_number": "1042", "merchant": "7"})

    def test_a_check_amount_that_is_no_number_is_dropped(self):
        for bad in ("12.00", {"v": 1}, True, 1e13, float("inf")):
            self.assertIsNone(
                restore._receipt_parsed({"amount": bad})["amount"], bad)

    def test_an_ordinary_reading_is_untouched(self):
        for ok in ({"merchant": "Invented Grocer", "date": "2026-03-04",
                    "total": 41.0, "tax": 2.0, "tip": None},
                   {"payee": "Invented Plumber", "amount": 88.0,
                    "check_number": "1042", "memo": None, "bank": "Inv Bank",
                    "date": None}):
            self.assertEqual(restore._receipt_parsed(dict(ok)), ok)


if __name__ == "__main__":
    unittest.main()
