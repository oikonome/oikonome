"""The Tax list sends a payee's tax number when its box is left and the
contractor mark when it is clicked, so one click can send both at once.
Each request changes only what it names and keeps the other from the row on
file, so the second has to read that row after the first has saved it.
"""

import os
import threading
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import merchant_dedup, merchant_identity, selfemploy

from .util import TODAY, _ensure_db, add_txn

PAYEE = "Shape Electric"


class TwoVendorSavesAtOnce(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web import security
        security._limiter._hits.clear()
        cls.app = appmod.app

    def _race(self, first: dict, second: dict):
        """The row after `second` arrives while `first` has read it and
        not yet saved."""
        client = TestClient(self.app)
        client.post("/api/signup", data={
            "email": f"both-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = client.get("/api/me").json()["tenant_id"]
        eid = client.post("/api/business/entities", json={
            "name": "Sample Works LLC",
            "structure": "single_member_llc"}).json()["id"]
        door = f"/api/business/entities/{eid}/vendors"
        client.post(door, json={"merchant": PAYEE, "reportable": True})
        real, parked, done = (selfemploy.mark_vendor, threading.Event(),
                              threading.Event())
        lone = threading.Lock()

        def mark(*a, **kw):
            if lone.acquire(blocking=False):
                parked.set()
                # the other request finishes here when nothing holds it
                done.wait(1.5)
            return real(*a, **kw)

        codes = []

        def send(body):
            codes.append(client.post(
                door, json={"merchant": PAYEE, **body}).status_code)

        with mock.patch.object(selfemploy, "mark_vendor", mark):
            one = threading.Thread(target=send, args=(first,))
            one.start()
            self.assertTrue(parked.wait(10))
            two = threading.Thread(
                target=lambda: (send(second), done.set()))
            two.start()
            for t in (one, two):
                t.join(30)
        self.assertEqual(codes, [200, 200])
        conn = tenancy.tenant_connect(tid)
        try:
            return selfemploy.vendor_on_file(conn, eid, PAYEE)
        finally:
            conn.close()

    def test_the_number_and_the_mark_both_stay(self):
        number, mark = {"tin_last4": "4321"}, {"reportable": False}
        for bodies in ((number, mark), (mark, number)):
            with self.subTest(first=bodies[0]):
                self.assertEqual(self._race(*bodies), {
                    "reportable": False, "tin_last4": "4321"})

    def test_a_save_beside_a_merge_keeps_the_number_the_merge_brings(self):
        """The merge moves the other payee's number onto this one. A save
        that names only the mark waits for it, and keeps that number."""
        client = TestClient(self.app)
        client.post("/api/signup", data={
            "email": f"merge-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = client.get("/api/me").json()["tenant_id"]
        eid = client.post("/api/business/entities", json={
            "name": "Sample Works LLC",
            "structure": "single_member_llc"}).json()["id"]
        door = f"/api/business/entities/{eid}/vendors"
        other = "Fern Tea Supply"
        conn = tenancy.tenant_connect(tid)
        self.addCleanup(conn.close)
        conn.execute("INSERT INTO accounts (id, name, type) "
                     "VALUES ('card', 'Everyday', 'depository')")
        for i, name in enumerate((PAYEE, other)):
            add_txn(conn, TODAY, 700.0 + i, name, merchant=name)
        merchant_dedup.apply(conn)
        self.assertEqual(client.post(door, json={
            "merchant": other, "tin_last4": "4321"}).status_code, 200)
        codes = []
        with conn.transaction():
            self.assertEqual(
                merchant_dedup.rename(conn, other, PAYEE)["rows"], 1)
            save = threading.Thread(target=lambda: codes.append(client.post(
                door, json={"merchant": PAYEE, "reportable": True}
            ).status_code))
            save.start()
            save.join(1.0)
        save.join(30)
        self.assertEqual(codes, [200])
        self.assertEqual(selfemploy.vendor_on_file(conn, eid, PAYEE), {
            "reportable": True, "tin_last4": "4321"})

    def test_a_save_that_waits_holds_nobody_else_up(self):
        """A save waiting for a merge has not taken the business row yet:
        with it in hand, deleting the business, the merge and the save
        would each wait for the next."""
        client = TestClient(self.app)
        client.post("/api/signup", data={
            "email": f"order-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = client.get("/api/me").json()["tenant_id"]
        eid = client.post("/api/business/entities", json={
            "name": "Sample Works LLC",
            "structure": "single_member_llc"}).json()["id"]
        merging, other = (tenancy.tenant_connect(tid),
                          tenancy.tenant_connect(tid))
        self.addCleanup(merging.close)
        self.addCleanup(other.close)
        codes = []
        with merging.transaction():
            merchant_identity._lock_identity(merging)
            save = threading.Thread(target=lambda: codes.append(client.post(
                f"/api/business/entities/{eid}/vendors",
                json={"merchant": PAYEE, "reportable": True}).status_code))
            save.start()
            save.join(1.0)
            self.assertTrue(save.is_alive())
            with other.transaction():
                other.execute("SELECT 1 FROM business_entity WHERE id = %s "
                              "FOR UPDATE NOWAIT", (eid,))
        save.join(30)
        self.assertEqual(codes, [200])


if __name__ == "__main__":
    unittest.main()
