"""Re-importing a file costs little more memory than importing it did.

A re-import looks up what an earlier reading of the file stored. Every
stored row keeps its whole source row, so holding all of them decoded beside
the file being read doubles the import, and a wide file the first import
accepted would end the process every household shares. The comparison reads
the stored source rows a few at a time instead.
"""

import datetime as dt
import tracemalloc
import unittest
from unittest import mock

from oikonome.sync import csvimport, reimport
from oikonome.sync.base import FileImportIds

from .util import add_txn, make_db, write_config

ROWS = 1_500
WIDE = 34
MAPPING = {"date": "Date", "name": "Description",
           "debit": "Debit", "credit": "Credit"}


def _line(i):
    return f"2026-{1 + i % 6:02d}-{1 + i % 28:02d}", f"SHOP {i}", 1 + i % 900


def _text():
    cells = ",".join(["a\U0001F600"] * WIDE)
    return "\n".join(
        ["Date,Description,Debit,Credit,"
         + ",".join(f"c{n}" for n in range(WIDE))]
        + [f"{day},{name},,-{amount}.00,{cells}"
           for day, name, amount in map(_line, range(ROWS))]) + "\n"


class AWideFileIsComparedAFewRowsAtATime(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self._import()

    def _import(self):
        return csvimport.import_csv(self.conn, "chk", _text(), MAPPING)

    def _as_the_printed_sign_was_read(self):
        """Every row under the id and amount an import gave it while a
        minus printed in the Credit column still flipped the row."""
        new, old = FileImportIds("csv", "chk"), FileImportIds("csv", "chk")
        with self.conn.transaction():
            for i in range(ROWS):
                day, name, amount = _line(i)
                day = dt.date.fromisoformat(day)
                self.conn.execute(
                    "UPDATE transactions SET id = %s, amount = %s"
                    " WHERE id = %s",
                    (old.id_for(day, amount, name), amount,
                     new.id_for(day, -amount, name)))

    def _reimport_measuring(self, step: str):
        """The import's result, and the memory `step` added at its peak as
        a share of what one decoded copy of the stored rows takes."""
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        before = tracemalloc.get_traced_memory()[0]
        rows = self.conn.execute("SELECT raw FROM transactions").fetchall()
        copy = tracemalloc.get_traced_memory()[0] - before
        del rows
        real, grew = getattr(reimport, step), []

        def measured(*a, **k):
            tracemalloc.reset_peak()
            held = tracemalloc.get_traced_memory()[0]
            try:
                return real(*a, **k)
            finally:
                grew.append(tracemalloc.get_traced_memory()[1] - held)
        with mock.patch.object(reimport, step, measured):
            result = self._import()
        return result, max(grew) / copy

    def test_a_file_imported_twice(self):
        result, share = self._reimport_measuring("adopt_rule_change")
        self.assertEqual((result["imported"], result["matched"]), (0, ROWS))
        self.assertLess(share, 0.6)

    def test_a_file_whose_every_row_an_earlier_rule_read_differently(self):
        self._as_the_printed_sign_was_read()
        result, share = self._reimport_measuring("adopt_rule_change")
        self.assertEqual(result["corrected"], ROWS)
        self.assertLess(share, 0.6)

    def test_a_file_whose_every_row_the_feed_now_holds(self):
        self._as_the_printed_sign_was_read()
        with self.conn.transaction():
            for i in range(ROWS):
                day, name, amount = _line(i)
                add_txn(self.conn, day, -amount, name, account="chk",
                        txn_id=f"feed-{i}")
        result, share = self._reimport_measuring("retire_absorbed")
        self.assertEqual(result["skipped_duplicates"], ROWS)
        self.assertEqual(result["corrected"], ROWS)
        self.assertLess(share, 0.6)


if __name__ == "__main__":
    unittest.main()
