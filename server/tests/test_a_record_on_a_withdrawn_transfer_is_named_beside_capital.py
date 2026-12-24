"""A record whose transfer the bank withdrew, and that no re-numbered
twin carries back, is left out of capital and nothing asks about it: no
pairing reads a linked record. So the capital figure says so in one
sentence beside its questions — on the page, the phone and the balance
sheet — and names what settles it: deleting the record, or recording the
money again when it arrives (specs/business-books.md, "A record whose
withdrawn transfer left the ledger").
"""
import datetime as dt

from oikonome.engine import equity, selfemploy

from .test_a_stopped_record_survives_its_deleted_transfer import _Stopped

D = dt.date


class ARecordOnAWithdrawnTransferIsNamed(_Stopped):

    def test_a_confirmed_contribution_whose_transfer_was_withdrawn(self):
        mid, txn = self._confirmed("contribution", 640.0, D(2026, 6, 3))
        self.assertEqual(self._cap()["withdrawn"], 0)
        self.assertIsNone(self._cap()["withdrawn_note"])
        before = self._cap()["contributions"]
        self._withdraw(txn)
        # past the twin wait, the sweep keeps it: it is the person's own
        self.assertEqual(equity.release_withdrawn_fronted(
            self.conn, [txn], older_than_days=0), 0)
        cap = self._cap()
        # still uncounted: the money never moved
        self.assertEqual(cap["contributions"], round(before - 640.0, 2))
        self.assertEqual(cap["withdrawn"], 1)
        self.assertEqual(
            cap["withdrawn_note"],
            "1 record's transfer was withdrawn by the bank — delete it, or "
            "record the money again when it arrives.")
        sheet = selfemploy.balance_sheet(self.conn, self.ent)
        self.assertIn(cap["withdrawn_note"], sheet["reconcile"])
        # deleting it settles it
        equity.delete_movement(self.conn, mid, self.ent)
        self.assertEqual(self._cap()["withdrawn"], 0)

    def test_two_records_read_in_the_plural(self):
        for day in (D(2026, 6, 3), D(2026, 6, 20)):
            _mid, txn = self._confirmed("contribution", 310.0, day)
            self._withdraw(txn)
        self.assertEqual(
            self._cap()["withdrawn_note"],
            "2 records' transfers were withdrawn by the bank — delete "
            "them, or record the money again when it arrives.")

    def test_a_retired_row_is_not_called_the_banks_doing(self):
        mid, txn = self._confirmed("contribution", 275.0, D(2026, 6, 3))
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s", (txn,))
        self.assertEqual(self._cap()["withdrawn"], 0)
