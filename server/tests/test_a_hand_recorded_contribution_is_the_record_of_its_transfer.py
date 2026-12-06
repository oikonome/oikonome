"""A contribution or draw recorded by hand, with no transaction linked, is
taken to be the record of the owner transfer it matches until the person
says otherwise (specs/business-books.md, "A contribution recorded by hand
and the transfer it may be"): that transfer is not counted as unrecorded
owner money, and the page does not offer to record it again, which would
count the same capital twice; it asks instead.
"""
import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import books, entities, equity, selfemploy

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

DAY = dt.date(2026, 6, 10)


class AHandRecordedContributionCoversItsTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"cov-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('bchk','it1','Ops Checking',"
            "'depository','checking',0)")
        self.ent = entities.create_entity(
            self.conn, name="Example Works LLC",
            structure="single_member_llc",
            business_start_date="2026-01-01")["id"]
        entities.assign_account(self.conn, "bchk", self.ent)

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _in(self, day, amount, name="Transfer from Household"):
        return add_txn(self.conn, day, -amount, name, account="bchk",
                       primary="TRANSFER_IN")

    def _out(self, day, amount):
        return add_txn(self.conn, day, amount, "Transfer to Household",
                       account="bchk", primary="TRANSFER_OUT")

    def _hand(self, kind, amount, day, entity=None):
        return equity.record_movement(self.conn, entity or self.ent,
                                      kind=kind, amount=amount,
                                      date=day.isoformat())

    def _transfers(self):
        return {t["txn_id"]: t for t in books.owner_transfers(
            books.entity_transactions(self.conn, self.ent))}

    def _unrecorded(self):
        return books.unrecorded_owner_money(
            books.entity_transactions(self.conn, self.ent))

    def test_one_recorded_contribution_covers_one_of_two_equal_transfers(self):
        first = self._in(DAY, 400.0)
        second = self._in(DAY + dt.timedelta(days=2), 400.0)
        hand = self._hand("contribution", 400.0, DAY + dt.timedelta(days=1))
        got = self._transfers()
        self.assertEqual(got[first]["owner_covered"],
                         {"kind": "contribution",
                          "date": (DAY + dt.timedelta(days=1)).isoformat(),
                          "amount": 400.0, "movement_id": hand["id"]})
        self.assertIsNone(got[second]["owner_covered"])
        self.assertEqual(self._unrecorded(), 400.0)
        # the covered transfer cannot be recorded a second time
        with self.assertRaises(equity.FrontedExpenseConflict):
            equity.record_owner_transfer(self.conn, self.ent, first)
        equity.record_owner_transfer(self.conn, self.ent, second)
        self.assertEqual(self._unrecorded(), 0.0)

    def test_the_card_counts_a_covered_transfer_as_recorded(self):
        self._in(DAY, 400.0)
        self._in(DAY, 30.0, "Deposit")
        self._hand("contribution", 400.0, DAY)
        self.conn.execute("UPDATE accounts SET balance_current = 432 "
                          "WHERE id = 'bchk'")
        sheet = selfemploy.balance_sheet(self.conn, self.ent)
        self.assertEqual(sheet["capital_gap"], 32.0)
        self.assertEqual(sheet["reconcile"], [
            "Net assets and capital differ by $32.00.",
            "$30.00 is owner money moved in, not yet recorded as a "
            "contribution — record it under Owner equity.",
            "$2.00 the books cannot see: balances from before the ledger "
            "begins, or money moved outside the linked accounts.",
            # the pair is a question until the person answers it
            "1 owner transfer is taken to be money recorded by hand for a "
            "nearby day — answer under Owner equity."])

    def test_the_nearest_transfer_is_the_one_covered(self):
        far = self._in(DAY, 250.0)
        near = self._in(DAY + dt.timedelta(days=4), 250.0)
        self._hand("contribution", 250.0, DAY + dt.timedelta(days=5))
        got = self._transfers()
        self.assertIsNone(got[far]["owner_covered"])
        self.assertIsNotNone(got[near]["owner_covered"])

    def test_a_recorded_contribution_that_matches_nothing_changes_nothing(self):
        tid = self._in(DAY, 400.0)
        self._hand("contribution", 399.0, DAY)
        self._hand("contribution", 400.0, DAY + dt.timedelta(days=6))
        self._hand("draw", 400.0, DAY)
        self.assertIsNone(self._transfers()[tid]["owner_covered"])
        self.assertEqual(self._unrecorded(), 400.0)

    def test_a_draw_covers_money_out(self):
        tid = self._out(DAY, 120.0)
        self._hand("draw", 120.0, DAY - dt.timedelta(days=3))
        self.assertEqual(self._transfers()[tid]["owner_covered"]["kind"],
                         "draw")
        self.assertEqual(self._unrecorded(), 0.0)
        self.assertEqual(
            next(t for t in books.entity_transactions(self.conn, self.ent)
                 if t["id"] == tid)["ledger_line"], "Owner draw")

    def test_another_businesss_contribution_never_covers(self):
        other = entities.create_entity(
            self.conn, name="Example Other LLC",
            structure="single_member_llc")["id"]
        tid = self._in(DAY, 400.0)
        self._hand("contribution", 400.0, DAY, entity=other)
        self.assertIsNone(self._transfers()[tid]["owner_covered"])

    def test_a_fronted_costs_orphaned_contribution_never_covers(self):
        """A contribution for a cost paid personally whose charge was
        removed is unlinked too, but it records the cost, not a
        transfer."""
        tid = self._in(DAY, 400.0)
        equity.record_movement(self.conn, self.ent, kind="contribution",
                               amount=400.0, date=DAY.isoformat(),
                               note=equity.FRONTED_NOTES["contribution"])
        self.assertIsNone(self._transfers()[tid]["owner_covered"])

    def test_a_linked_contribution_covers_only_its_own_transfer(self):
        first = self._in(DAY, 400.0)
        second = self._in(DAY + dt.timedelta(days=1), 400.0)
        equity.record_owner_transfer(self.conn, self.ent, first)
        got = self._transfers()
        self.assertEqual(got[first]["owner_recorded"], "contribution")
        self.assertIsNone(got[second]["owner_covered"])
        self.assertEqual(self._unrecorded(), 400.0)

    def test_a_years_rows_read_the_cover_the_whole_history_gives(self):
        """A transfer on the last day of a year covered by a contribution
        dated in the next is covered in the year's rows too."""
        tid = self._in(dt.date(2025, 12, 31), 400.0)
        self._hand("contribution", 400.0, dt.date(2026, 1, 2))
        year = {t["id"]: t for t in
                books.entity_transactions(self.conn, self.ent, 2025)}
        self.assertEqual(year[tid]["owner_covered"]["kind"], "contribution")
        self.assertEqual(year[tid]["ledger_line"], "Owner contribution")


    def test_a_hand_record_being_written_makes_the_transfer_wait(self):
        """A contribution recorded by hand in one request and the same
        transfer's "Record as a contribution" in another exclude each
        other: the second waits for the first and then sees it, so one
        transfer never gets two contributions."""
        import threading
        tid = self._in(DAY, 400.0)
        other = tenancy.tenant_connect(self.tid)
        self.addCleanup(other.close)
        tx = other.transaction()
        tx.__enter__()
        equity.record_by_hand(other, self.ent, kind="contribution",
                              amount=400.0, date=DAY.isoformat())
        got = {}

        def press():
            try:
                got["r"] = equity.record_owner_transfer(self.conn, self.ent,
                                                        tid)["kind"]
            except equity.FrontedExpenseConflict:
                got["r"] = "refused"
        th = threading.Thread(target=press)
        th.start()
        th.join(1.5)
        self.assertTrue(th.is_alive(), got)     # waiting on the hand record
        tx.__exit__(None, None, None)
        th.join(10)
        self.assertEqual(got, {"r": "refused"})
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) AS n FROM equity_movement WHERE entity_id = %s",
            (self.ent,)).fetchone()["n"], 1)
        self.assertEqual(self._unrecorded(), 0.0)


if __name__ == "__main__":
    unittest.main()
