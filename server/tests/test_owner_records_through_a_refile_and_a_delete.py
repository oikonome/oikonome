"""A contribution typed by hand and confirmed as the record of an owner
transfer is the person's own figure. Re-filing that transfer afterwards
(as revenue, a refund, anything but a transfer) and then deleting it for
good must neither destroy the record nor move what capital reads: the
delete changes nothing the person can see in the capital figure."""

import datetime as dt
import unittest

from oikonome.engine import books
from oikonome.sync import base
from oikonome.web import data

from .test_a_hand_record_and_its_transfer_are_asked_once import _Books


class AConfirmedRecordThroughARefileAndADelete(_Books):
    def test_the_record_stays_and_capital_does_not_move(self):
        day = dt.date(2026, 8, 4)
        txn = self._in(day, 1240.0)
        typed = self._hand("contribution", 1240.0, day, note="seed money")
        self._answer(typed["id"], txn, "covers", "same")
        for cat in ("INCOME", "GENERAL_MERCHANDISE"):
            data.set_category(self.conn, txn, cat)
            role = books.transfer_role_now(self.conn, self.ent, txn)
            self.assertNotIn(role, ("owner_in", "owner_out"), cat)
            before = self._cap()["contributions"]
        base.purge_account_data(self.conn, self.acct)
        m = self._movements().get(typed["id"])
        self.assertIsNotNone(m, "the hand record went with the row")
        self.assertEqual((m["amount"], m["note"]), (1240.0, "seed money"))
        self.assertEqual(self._cap()["contributions"], before)

    def test_a_confirmed_draw_refiled_as_a_cost_keeps_its_record(self):
        day = dt.date(2026, 9, 14)
        txn = self._out(day, 615.0)
        typed = self._hand("draw", 615.0, day, note="owner pay")
        self._answer(typed["id"], txn, "covers", "same")
        data.set_category(self.conn, txn, "GENERAL_SERVICES")
        self.assertEqual(books.transfer_role_now(self.conn, self.ent, txn),
                         "cost")
        before = self._cap()["draws"]
        base.purge_account_data(self.conn, self.acct)
        m = self._movements().get(typed["id"])
        self.assertIsNotNone(m, "the hand record went with the row")
        self.assertEqual((m["amount"], m["note"]), (615.0, "owner pay"))
        self.assertEqual(self._cap()["draws"], before)


if __name__ == "__main__":
    unittest.main()
