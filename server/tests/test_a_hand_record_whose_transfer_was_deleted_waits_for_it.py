"""A hand record that was taken to be an open transfer, whose transfer is
then deleted (its account deleted, an import undone), waits for THAT
transfer to return (specs/business-books.md, "A contribution recorded by
hand and the transfer it may be").

Without this it was free to pair again, and could read as a repeat of
another transfer of the same amount already recorded with the button on
another account of the business: that record was then left out of
capital until the person answered, so deleting an account dropped the
capital figure by money that did move. The record remembers that its
transfer was deleted (`equity_movement.cover_lost_at`); while it does,
it pairs only with an open transfer — the deleted one coming back — and
is asked about there. Capital never moves on the delete.
"""
import datetime as dt
import uuid

from oikonome.engine import entities
from oikonome.sync import base

from .test_a_hand_record_and_its_transfer_are_asked_once import _Books
from .util import add_txn

D = dt.date


class AHandRecordWhoseTransferWasDeletedWaitsForIt(_Books):

    def _second_account(self):
        acct = f"s{uuid.uuid4().hex[:6]}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Reserve Savings',"
            "'depository','savings',0)", (acct,))
        entities.assign_account(self.conn, acct, self.ent)
        return acct

    def _in_on(self, acct, day, amount):
        return add_txn(self.conn, day, -amount, "Transfer from Household",
                       account=acct, primary="TRANSFER_IN")

    def _stored(self, mid):
        return self.conn.execute(
            "SELECT * FROM equity_movement WHERE id = %s", (mid,)).fetchone()

    def _setup(self):
        other = self._second_account()
        day = D(2026, 7, 14)
        covered = self._in(day, 700.0)
        typed = self._hand("contribution", 700.0, day)
        self.assertEqual(self._transfers()[covered]["owner_covered"]
                         ["movement_id"], typed["id"])
        pressed_on = self._in_on(other, day + dt.timedelta(days=2), 700.0)
        pressed = self._press(pressed_on)
        return typed, pressed, pressed_on

    def test_deleting_the_covered_transfers_account_moves_no_capital(self):
        typed, pressed, pressed_on = self._setup()
        before = self._cap()
        base.purge_account_data(self.conn, self.acct)
        after = self._cap()
        self.assertEqual(after["contributions"], before["contributions"])
        # never offered as a repeat of the other recorded transfer
        self.assertIsNone(self._transfers()[pressed_on]["owner_repeated"])
        self.assertEqual(after["questions"], 0)
        self.assertIsNotNone(self._stored(typed["id"])["cover_lost_at"])
        self.assertIsNone(self._movements()[pressed["id"]]["not_counted"])

    def test_the_returning_transfer_is_asked_about_and_the_link_clears_it(
            self):
        typed, _pressed, _on = self._setup()
        base.purge_account_data(self.conn, self.acct)
        before = self._cap()["contributions"]
        # the account linked again: the transfer comes back, open
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Checking',"
            "'depository','checking',0)", (self.acct,))
        entities.assign_account(self.conn, self.acct, self.ent)
        back = self._in(D(2026, 7, 14), 700.0)
        cover = self._transfers()[back]["owner_covered"]
        self.assertEqual(cover["movement_id"], typed["id"])
        self.assertEqual(self._cap()["questions"], 1)
        self.assertEqual(self._cap()["contributions"], before)
        self._answer(typed["id"], back, "covers", "same")
        self.assertIsNone(self._stored(typed["id"])["cover_lost_at"])
        self.assertEqual(self._cap()["contributions"], before)

    def test_a_record_never_taken_for_a_deleted_transfer_pairs_as_before(
            self):
        """The released rule, where no delete happened: a hand record
        typed beside a recorded transfer is asked about as a repeat."""
        other = self._second_account()
        day = D(2026, 7, 14)
        on = self._in_on(other, day, 700.0)
        self._press(on)
        self._hand("contribution", 700.0, day + dt.timedelta(days=1))
        self.assertIsNotNone(self._transfers()[on]["owner_repeated"])
