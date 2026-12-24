"""A delete runs under the household's pairing lock, which every owner
transfer writer waits on. It reads a business's whole history there only
to find an unanswered pair whose left-out half must be stopped before the
row goes — so it reads it only when such a pair can exist: a hand record
counting now, of the deleted record's amount, dated near its transfer.
Otherwise the delete holds the lock for no history read at all."""

import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import books
from oikonome.sync import base

from .test_a_hand_record_and_its_transfer_are_asked_once import _Books


class TheDeleteReadsHistoryOnlyForAPossiblePair(_Books):
    def _purge_counting_reads(self):
        real = books.entity_transactions
        calls = []

        def spy(conn, entity_id, year=None):
            calls.append(entity_id)
            return real(conn, entity_id, year)
        with mock.patch.object(books, "entity_transactions", spy):
            base.purge_account_data(self.conn, self.acct)
        return calls

    def test_no_read_when_no_hand_record_could_repeat_it(self):
        day = dt.date(2026, 8, 4)
        self._press(self._in(day, 830.0))
        # a hand record that counts, of another amount and a far date
        self._hand("contribution", 455.0, dt.date(2026, 6, 1))
        before = self._cap()["contributions"]
        self.assertEqual(self._purge_counting_reads(), [])
        self.assertEqual(self._cap()["contributions"], before)

    def test_a_waiting_pair_is_still_found_and_counts_once(self):
        day = dt.date(2026, 8, 4)
        txn = self._in(day, 830.0)
        self._press(txn)
        self._hand("contribution", 830.0, day + dt.timedelta(days=2))
        before = self._cap()
        self.assertEqual(before["questions"], 1)
        self.assertEqual(len(self._purge_counting_reads()), 1)
        self.assertEqual(self._cap()["contributions"],
                         before["contributions"])


if __name__ == "__main__":
    unittest.main()
