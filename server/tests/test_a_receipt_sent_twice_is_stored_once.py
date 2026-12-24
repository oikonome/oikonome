"""A receipt file sent again is the one already stored.

An upload whose answer never reached the phone is sent again with the same
file. The household must end with one receipt where the first landed, the
second answered as a success. The same file on another charge, or attached
again after a delete, is a person's own act and is stored.
"""
import datetime as dt
import threading
import unittest
import uuid
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import (
    llm_categorize,
    receipt_match,
    receipts,
    storage_quota,
)
from oikonome.web import api_receipts

from .test_waiting_receipt_doors import _app, _signup
from .util import add_txn


def _file(name):
    return {"file": ("r.png", b"\x89PNG" + name.encode(), "image/png")}


class SentTwiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        cls.owner, cls.tid = _signup(cls.app, "twice")
        conn = tenancy.tenant_connect(cls.tid)
        try:
            cls.a, cls.b = [
                add_txn(conn, dt.date.today(), amt, "PAPER LANTERN SUPPLY",
                        account="chk") for amt in (31.0, 32.0)]
        finally:
            conn.close()

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(self.conn.close)

    def _attach(self, txn, name, client=None):
        r = (client or self.owner).post(
            f"/api/transactions/{txn}/receipt", files=_file(name))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _snap(self, name, send_id=None):
        r = self.owner.post("/api/receipts", files=_file(name),
                            data={"send_id": send_id} if send_id else None)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _stored(self, name):
        return self.conn.execute(
            "SELECT count(*) AS n FROM receipts WHERE image = %s",
            (_file(name)["file"][1],)).fetchone()["n"]

    def test_the_same_file_on_the_same_charge_is_the_stored_one(self):
        first, again = self._attach(self.a, "one"), self._attach(self.a, "one")
        self.assertEqual(again["id"], first["id"])
        self.assertIn(first["id"], [r["id"] for r in again["receipts"]])
        self.assertEqual(self._stored("one"), 1)
        told = self.conn.execute(
            "SELECT count(*) AS n FROM activity_log"
            " WHERE detail->>'receipt_id' = %s", (first["id"],)).fetchone()
        self.assertEqual(told["n"], 1)

    def test_a_snap_sent_again_is_the_waiting_one(self):
        first, again = self._snap("snap"), self._snap("snap")
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self._stored("snap"), 1)

    def test_a_snap_matched_before_it_is_sent_again_does_not_wait_too(self):
        first = self._snap("matched")
        self.assertTrue(
            receipt_match.match_by_hand(self.conn, first["id"], self.a))
        again = self._snap("matched")
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self._stored("matched"), 1)
        # and the answer says where it is: on that charge, not waiting
        self.assertIsNone(first["txn_id"])
        self.assertEqual(again["txn_id"], self.a)

    def _age(self, rid, how):
        self.conn.execute("UPDATE receipts SET created_at = now() - %s::interval"
                          " WHERE id = %s", (how, rid))

    def test_a_snap_of_a_file_from_long_ago_is_a_new_receipt(self):
        for name, matched in (("old-paired", True), ("old-waiting", False)):
            first = self._snap(name)
            if matched:
                receipt_match.match_by_hand(self.conn, first["id"], self.a)
            self._age(first["id"], "61 minutes")
            again = self._snap(name)
            self.assertNotEqual(again["id"], first["id"], name)
            self.assertIsNone(again["txn_id"])
            self.assertIn(again["id"], [w["id"] for w in again["waiting"]])

    def test_a_photo_offered_again_days_later_is_the_stored_one(self):
        """The phone sends the photo's own id with every try, so a retry
        finds what the first one stored at any age, waiting or paired, and
        never leaves a second receipt to pair with another charge."""
        for name, matched in (("late-waiting", False), ("late-paired", True)):
            sid = str(uuid.uuid4())
            first = self._snap(name, sid)
            if matched:
                receipt_match.match_by_hand(self.conn, first["id"], self.a)
            self._age(first["id"], "9 days")
            again = self._snap(name, sid)
            self.assertEqual(again["id"], first["id"], name)
            self.assertEqual(again["txn_id"], self.a if matched else None)
            self.assertEqual(self._stored(name), 1)

    def test_the_same_picture_picked_twice_on_purpose_stays_two(self):
        first, other = (self._snap("both", str(uuid.uuid4()))
                        for _ in range(2))
        self.assertNotEqual(first["id"], other["id"])
        self.assertEqual(self._stored("both"), 2)

    def test_an_id_that_is_no_id_is_ignored_not_refused(self):
        first = self._snap("odd", "not-an-id")
        self.assertEqual(self._snap("odd", "not-an-id")["id"], first["id"])

    def test_a_photo_stored_on_a_charge_since_gone_is_still_found(self):
        """The first try landed and its answer was lost; the charge then
        left the ledger. The retry finds the receipt instead of being told
        the charge is gone."""
        sid = str(uuid.uuid4())
        txn = add_txn(self.conn, dt.date.today(), 33.0,
                      "PAPER LANTERN SUPPLY", account="chk")
        door = f"/api/transactions/{txn}/receipt"
        r = self.owner.post(door, files=_file("left"), data={"send_id": sid})
        self.assertEqual(r.status_code, 200, r.text)
        self.conn.execute("UPDATE transactions SET removed = 1 WHERE id = %s",
                          (txn,))
        again = self.owner.post(door, files=_file("left"),
                                data={"send_id": sid})
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["id"], r.json()["id"])
        # one never stored is told apart from a fault of the photo
        r = self.owner.post(door, files=_file("never"),
                            data={"send_id": str(uuid.uuid4())})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["error"], "no_transaction")
        self.assertEqual(r.json()["detail"], "no such transaction")

    def test_a_failed_read_is_tried_again_when_the_file_is_sent_again(self):
        for name, send in (("bad", lambda n: self._attach(self.a, n)),
                           ("bad-snap", self._snap)):
            rid = send(name)["id"]
            for status, reads in (("failed", 1), ("parsed", 0)):
                self.conn.execute("UPDATE receipts SET status = %s"
                                  " WHERE id = %s", (status, rid))
                with mock.patch.object(llm_categorize, "configured",
                                       return_value=True), \
                        mock.patch.object(
                            api_receipts, "_parse_receipt_async") as read:
                    self.assertEqual(send(name)["id"], rid)
                self.assertEqual(read.call_count, reads, (name, status))

    def test_a_person_can_still_put_it_on_another_charge(self):
        first, other = self._attach(self.a, "two"), self._attach(self.b, "two")
        self.assertNotEqual(first["id"], other["id"])
        # attached by hand to a charge, it can still be snapped as waiting
        self.assertNotIn(self._snap("two")["id"], (first["id"], other["id"]))

    def test_a_check_and_a_receipt_are_not_each_other(self):
        rid = self._attach(self.a, "kind")["id"]
        check, fresh = receipts.add_once(
            self.conn, self.a, _file("kind")["file"][1], "image/png", "check")
        self.assertTrue(fresh)
        self.assertNotEqual(check, rid)

    def test_a_deleted_one_can_be_attached_again(self):
        first = self._attach(self.a, "gone")
        self.assertEqual(self.owner.delete(
            f"/api/receipts/{first['id']}").status_code, 200)
        self.assertNotEqual(self._attach(self.a, "gone")["id"], first["id"])
        self.assertEqual(self._stored("gone"), 1)

    def test_a_full_storage_does_not_refuse_what_is_already_stored(self):
        first = self._attach(self.a, "full")
        with mock.patch.object(storage_quota, "quota_bytes", lambda: 1):
            self.assertEqual(self._attach(self.a, "full")["id"], first["id"])

    def test_another_household_stores_its_own(self):
        mine = self._attach(self.a, "ours")
        other, tid = _signup(self.app, "twice-b")
        conn = tenancy.tenant_connect(tid)
        try:
            txn = add_txn(conn, dt.date.today(), 31.0, "PAPER LANTERN SUPPLY",
                          account="chk")
        finally:
            conn.close()
        theirs = self._attach(txn, "ours", client=other)
        self.assertNotEqual(theirs["id"], mine["id"])

    def test_two_at_once_land_one(self):
        # both are past the first look before either stores
        gate, real = threading.Barrier(2, timeout=20), receipts._optimize

        def together(*a):
            gate.wait()
            return real(*a)

        for txn, name in ((self.a, "race"), (None, "race-snap")):
            got, errs = [], []

            def send(txn=txn, name=name, got=got, errs=errs):
                conn = tenancy.tenant_connect(self.tid)
                try:
                    got.append(receipts.add_once(
                        conn, txn, _file(name)["file"][1], "image/png"))
                except Exception as e:                    # noqa: BLE001
                    errs.append(e)
                finally:
                    conn.close()

            with mock.patch.object(receipts, "_optimize", together):
                ts = [threading.Thread(target=send) for _ in range(2)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(30)
            self.assertEqual(errs, [])
            self.assertEqual(len({rid for rid, _ in got}), 1)
            self.assertEqual(sorted(fresh for _, fresh in got), [False, True])
            self.assertEqual(self._stored(name), 1)


if __name__ == "__main__":
    unittest.main()
