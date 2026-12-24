"""A receipt line of any length is read in linear time and stored capped.

Every read of a receipt's lines (the transaction's receipt panel, the
Items page, the itemized report) asks whether each line is the tender
rather than something bought. The server is one process, so a line whose
test runs in quadratic time freezes it for every household. Two guards:
the tender test is linear whatever it is handed, and a restored line's
description is cut to the same length a parsed one is, so no archive
plants a line longer than the app itself would store.
"""
import os
import tempfile
import time
import unittest

from oikonome.engine import receipts
from oikonome.sync import export, restore

from .util import make_db


class TenderTestIsLinear(unittest.TestCase):
    def _fast(self, fn, text):
        t0 = time.perf_counter()
        fn(text)
        took = time.perf_counter() - t0
        self.assertLess(took, 0.5, f"{len(text)} chars took {took:.2f}s")

    def test_a_megabyte_description_returns_at_once(self):
        for unit in ("payment ", "card ", "online x "):
            self._fast(receipts.is_tender_line, unit * (1_000_000 // len(unit)))

    def test_the_word_test_is_linear_even_unclipped(self):
        # the guard beside the pattern must not be the only thing keeping
        # it fast: the pattern itself is linear on a long input
        for unit in ("payment ", "visa ", "debit " * 3 + "payment ",
                     "card", "x", "#"):
            self._fast(receipts._is_tender_unclipped,
                       unit * (1_000_000 // len(unit)))


class TenderVerdictsUnchanged(unittest.TestCase):
    CASES = {
        "VISA 1234": True,
        "  Mastercard": True,
        "American Express": True,
        "Sub-total": True,
        "TOTAL": True,
        "Balance due": True,
        "Amount tendered": True,
        "change": True,
        "Sales tax": True,
        "card payment": True,
        "Payment - Card ending 9": True,
        "Online payment": True,
        "payment by cheque": True,
        "PAYMENT CASH": True,
        "cash payment": True,      # a line that starts with the tender
        "a cash payment": False,   # cash only counts after the word
        "check payment": False,    # likewise check
        "payment": False,
        "Cardigan payment plan": False,
        "Paymentcard": False,
        "Bread": False,
        "Visa gift wrap": False,    # bought, whatever the first word
        "Gift wrap visa": False,
        "Payment card": True,
        "web payment": True,
        "payment, online": True,
        "": False,
        None: False,
    }

    def test_each_verdict(self):
        for text, want in self.CASES.items():
            with self.subTest(text=text):
                self.assertIs(receipts.is_tender_line(text), want)


class RestoredDescriptionIsCapped(unittest.TestCase):
    def test_a_restored_over_long_description_and_tag_are_stored_cut(self):
        src = make_db()
        self.addCleanup(src.close)
        rid = src.execute(
            "INSERT INTO receipts (image, mime, kind) VALUES "
            "(%s, 'image/jpeg', 'receipt') RETURNING id",
            (os.urandom(512),)).fetchone()["id"]
        long_desc = "payment " * 5000
        long_tag = "errands " * 5000
        src.execute(
            "INSERT INTO receipt_items (receipt_id, line, description, qty, "
            "amount, tag) VALUES (%s, 1, %s, 1, 7.25, %s)",
            (rid, long_desc, long_tag))
        with tempfile.TemporaryFile() as fh:
            export.build_zip(src, out=fh)
            fh.seek(0)
            data = fh.read()
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, data)
        row = dest.execute(
            "SELECT description, tag FROM receipt_items").fetchone()
        self.assertEqual(row["description"],
                         long_desc[:receipts.ITEM_DESC_MAX])
        # cut as the tag editor cuts a typed tag
        self.assertEqual(row["tag"], long_tag.strip()[:receipts.ITEM_TAG_MAX])


if __name__ == "__main__":
    unittest.main()
