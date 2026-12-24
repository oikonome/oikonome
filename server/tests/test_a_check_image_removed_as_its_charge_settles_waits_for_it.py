"""Removing a check image waits for a settlement of its charge instead of
deadlocking with it.

A hold that settles locks the charge's rows and then moves its receipts to
the posted row. A removal that takes the receipt first and the charge second
holds what the settlement wants while it wants what the settlement holds:
Postgres ends one of them, the person's removal or the sync's carry.

Every payee and amount is invented.
"""
import unittest
from unittest import mock

from oikonome.engine import receipts, splits
from oikonome.sync import reanchor

from .lock_order_util import (Gate, Side, deadlocks, deadlocks_since,
                              tenant_of, waits_on_a_lock)
from .test_check_images import CHECK_JSON, _check_transport, _enable_llm
from .util import TODAY, make_db, write_config


class ACheckImageRemovedAsItsChargeSettlesWaitsForIt(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        _enable_llm(self.conn)
        for tid, pending in (("hold", 1), ("posted", 0)):
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount,"
                " name, category_primary, category_plaid, category_source,"
                " check_number, pending, removed, raw) VALUES (%s, 'chk',"
                " %s, 210, 'CHECK PAID', 'TRANSFER_OUT', 'TRANSFER_OUT',"
                " 'plaid', '57', %s, 0, '{}'::jsonb)", (tid, TODAY, pending))
        self.rid = receipts.add(self.conn, "hold", b"\x89PNG-1", "image/png",
                                kind="check")
        receipts.parse_one(self.conn, self.rid, transport=_check_transport(
            {**CHECK_JSON, "payee": "ACME PLUMBING"}))

    def test_a_removal_during_a_settlement_waits_and_both_land(self):
        gate, before = Gate(), deadlocks()

        def settle(conn):
            # the retire and the carry are one step, as the sync makes them
            with conn.transaction():
                reanchor.hold_pairing_and_people_locks(conn)
                conn.execute("UPDATE transactions SET removed = 1"
                             " WHERE id = 'hold'")
                return reanchor.carry(conn, "hold", "posted")

        tid = tenant_of(self.conn)
        sync = Side(tid, settle)
        person = Side(tid, lambda c: receipts.delete(c, self.rid))
        with mock.patch.object(splits, "move_split",
                               gate.wrap(splits.move_split)):
            sync.start()
            try:
                self.assertTrue(gate.reached.wait(10))
                person.start()
                self.assertTrue(waits_on_a_lock(person.pid))
            finally:
                gate.go.set()
            self.assertTrue(sync.finish())
            self.assertTrue(person.finish())
        self.assertEqual((sync.error, person.error), (None, None))
        self.assertEqual(deadlocks_since(before), 0)
        self.assertEqual(sync.result["receipts"], 1)
        self.assertEqual(person.result, 1)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM receipts").fetchone()["n"], 0)


if __name__ == "__main__":
    unittest.main()
