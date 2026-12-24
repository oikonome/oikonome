"""Correcting a re-imported file's rows moves them in batches.

Moving one row costs a pass over the whole ledger, so a statement whose
every line changed sign must not be moved line by line. Identical lines
are the hard case: each one's new id is the id the next is leaving, a
chain that frees one place at a time when it is walked in file order."""

import unittest
from unittest import mock

from oikonome.sync import adopt, pdfimport, reimport

from .util import add_txn, make_db, write_config


class _Case(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def counted(self, fn):
        """(result, how many batches of rows it moved)."""
        real, calls = adopt._rewrite_txn_slice, []

        def spy(conn, run):
            calls.append(len(run))
            return real(conn, run)
        with mock.patch.object(adopt, "_rewrite_txn_slice", spy):
            return fn(), len(calls)

    def names(self):
        return {r["id"]: r["name"] for r in self.conn.execute(
            "SELECT id, name FROM transactions WHERE id LIKE 'csv:%'")}


class LandTests(_Case):
    def _rows(self, *ids):
        for i in ids:
            add_txn(self.conn, "2024-03-01", 5, f"ROW {i}", txn_id=f"csv:{i}")

    def test_a_long_chain_lands_in_a_few_batches(self):
        n = 60
        self._rows(*range(n))
        self.conn.execute("INSERT INTO transaction_notes (txn_id, note)"
                          " VALUES ('csv:7', 'kept')")
        moves = [(f"csv:{i}", f"csv:{i + 1}") for i in range(n)]
        done, batches = self.counted(
            lambda: reimport.land(self.conn, moves, []))
        self.assertEqual(done, n)
        self.assertEqual(self.names(),
                         {f"csv:{i + 1}": f"ROW {i}" for i in range(n)})
        self.assertEqual(self.conn.execute(
            "SELECT txn_id FROM transaction_notes").fetchone()["txn_id"],
            "csv:8")
        self.assertLessEqual(batches, 3)

    def test_a_move_whose_place_never_frees_up_is_left_undone(self):
        self._rows("a", "b", "c", "x", "y", "held", "free")
        done, _ = self.counted(lambda: reimport.land(self.conn, [
            ("csv:a", "csv:b"), ("csv:b", "csv:held"),    # blocked at the end
            ("csv:x", "csv:y"), ("csv:y", "csv:x"),       # each on the other
            ("csv:gone", "csv:new"),                      # no such row
            ("csv:c", "csv:d"), ("csv:free", "csv:d")], []))
        self.assertEqual(done, 1)
        self.assertEqual(self.names(), {
            "csv:a": "ROW a", "csv:b": "ROW b", "csv:held": "ROW held",
            "csv:x": "ROW x", "csv:y": "ROW y", "csv:free": "ROW free",
            "csv:d": "ROW c"})


class StatementTests(_Case):
    def _import(self, text):
        with mock.patch.object(pdfimport, "extract_statement",
                               return_value=(text, None)):
            return pdfimport.import_pdf(self.conn, "chk", b"", amount_sign="bank")

    def _amounts(self):
        return sorted(float(r["amount"]) for r in self.conn.execute(
            "SELECT amount FROM transactions WHERE id LIKE 'pdf:%'"
            " AND removed = 0"))

    def test_identical_lines_that_shift_by_one_are_moved_together(self):
        n = 40
        lines = "01/05/2025 DEPOSIT FOO 4.50\n" \
            + "01/05/2025 DEPOSIT FOO -4.50\n" * n
        self._import(lines)
        self.assertEqual(self._amounts(), [-4.5] + [4.5] * n)
        r, batches = self.counted(
            lambda: self._import("Withdrawals\n" + lines))
        self.assertEqual(self._amounts(), [4.5] * (n + 1))
        self.assertEqual(r["imported"], 0)
        self.assertLessEqual(batches, 3)

    def test_a_statement_read_with_the_wrong_signs_is_corrected_together(self):
        lines = "".join(f"01/{d:02d}/2025 DEPOSIT FOO {d}.00\n"
                        for d in range(1, 29))
        self._import(lines)
        r, batches = self.counted(
            lambda: self._import("Withdrawals\n" + lines))
        self.assertEqual(r["corrected"], 28)
        self.assertEqual(self._amounts(), [float(d) for d in range(1, 29)])
        self.assertLessEqual(batches, 3)


if __name__ == "__main__":
    unittest.main()
