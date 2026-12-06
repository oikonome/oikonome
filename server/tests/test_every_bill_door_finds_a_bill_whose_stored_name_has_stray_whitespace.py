"""Every door that names a bill acts on the bill the list showed, whatever
whitespace its stored name carries.

A stored name can hold leading, trailing or doubled whitespace (an older
write, a feed's display name, a restored file that cut a name mid-word).
The list prints the name as stored and both clients send back what they
were shown, but request bodies are read trimmed — so a door matching the
stored name by string finds no row for a bill that is on the page.

The invariant, for every door that takes a bill's name: the bill is found
through the one resolver (`bills.named_bill`), the door acts on the stored
row, and whatever it keeps under the bill's name (pause list, dismissed
hints) is kept under the name the list reads it back by. A door can never
answer 200 with nothing affected, or 404 "renamed or deleted", for a bill
that exists.
"""
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, budget

from .util import _ensure_db, seed_accounts, write_config


def _client() -> TestClient:
    os.environ["OIKONOME_DEV"] = "1"
    _ensure_db()
    import oikonome.web.app as appmod
    appmod.DEV_MODE = True
    return TestClient(appmod.app)


# clean name the bill is added under -> the name its row is then made to hold
STORED_SHAPES = {
    "trailing": ("Harbor Gym", "Harbor Gym  "),
    "leading": ("Cedar Internet", "  Cedar Internet"),
    "both ends and a tab": ("Maple Water", " Maple Water\t "),
    "doubled inside and trailing": ("Birch Lawn Care", "Birch  Lawn Care "),
}


class EveryBillDoorFindsAWhitespaceName(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from oikonome.web import security
        security._limiter._hits.clear()
        cls.client = _client()
        r = cls.client.post("/api/signup", data={
            "email": f"billspace-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()

    def _sql(self, q, args=()):
        conn = tenancy.tenant_connect(self.tid)
        try:
            cur = conn.execute(q, args)
            return cur.fetchall() if cur.description else None
        finally:
            conn.close()

    def _cfg(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return budget.load_config(conn)
        finally:
            conn.close()

    def _row(self, stored):
        rows = self._sql("SELECT active, amount FROM bills WHERE payee=%s",
                         (stored,))
        return rows[0] if rows else None

    def _make(self, clean, stored):
        self._sql("DELETE FROM bills WHERE id=%s", (bills._slug(clean),))
        r = self.client.post("/api/bills/save", json={
            "payee": clean, "amount": 20, "cadence": "MONTHLY:1"})
        self.assertEqual(r.status_code, 200, r.text)
        self._sql("UPDATE bills SET payee=%s WHERE payee=%s", (stored, clean))
        self.assertIsNotNone(self._row(stored))

    def _post(self, door, stored, **more):
        # both clients send the name exactly as the list printed it
        return self.client.post(f"/api/bills/{door}",
                                json={"payee": stored, **more})

    def test_the_resolver_finds_the_row_and_only_that_row(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                conn = tenancy.tenant_connect(self.tid)
                try:
                    for asked in (stored, stored.strip(), clean):
                        got = bills.named_bill(conn, asked)
                        self.assertIsNotNone(got, repr(asked))
                        self.assertEqual(got["payee"], stored)
                    # another bill's name, another casing, and nothing at
                    # all name no bill
                    self.assertIsNone(bills.named_bill(conn, clean + " Two"))
                    self.assertIsNone(bills.named_bill(conn, clean.upper()))
                    self.assertIsNone(bills.named_bill(conn, ""))
                    self.assertIsNone(bills.named_bill(conn, None))
                finally:
                    conn.close()

    def test_the_prefill_reads_the_bill(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                r = self.client.get("/api/bills/bill",
                                    params={"payee": stored.strip()})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["payee"], stored)

    def test_history_reads_the_bill(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                r = self.client.get("/api/bills/history",
                                    params={"payee": stored.strip()})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertIsNotNone(r.json()["bill"], "read as no bill")

    def test_pause_and_resume_act_on_the_bill(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                r = self._post("toggle", stored, disabled=True)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertTrue(r.json()["disabled"])
                # under the name the list looks the pause up by
                self.assertIn(stored, self._cfg().get("disabled_bills") or [])
                listed = [b for b in self.client.get("/api/bills").json()
                          ["bills"] if b["payee"] == stored]
                self.assertTrue(listed and listed[0]["disabled"], listed)
                r = self._post("toggle", stored, disabled=False)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertFalse(r.json()["disabled"])
                self.assertNotIn(stored,
                                 self._cfg().get("disabled_bills") or [])

    def test_a_dismissed_hint_is_kept_under_the_stored_name(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            for target, key in (("health", "dismissed_health"),
                                ("fit", "dismissed_hints")):
                with self.subTest(shape=shape, target=target):
                    self._make(clean, stored)
                    asked = []

                    def _analysis(conn, today=None, *, payee=None):
                        asked.append(payee)
                        return {stored: {
                            "health": "stale", "suggestion": None,
                            "fit": {"kind": "cadence", "cadence": "WEEKLY:1",
                                    "by_month_day": None, "amount": 20.0}}}
                    with mock.patch.object(bills, "analyze_bills", _analysis):
                        r = self._post("hint", stored, target=target)
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertEqual(asked, [stored])
                    self.assertIn(stored, self._cfg().get(key) or {})
                    r = self._post("hint", stored, target=target,
                                   action="restore")
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertNotIn(stored, self._cfg().get(key) or {})

    def test_remove_restore_and_delete_act_on_the_bill(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                r = self._post("delete", stored)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["affected"], 1)
                self.assertFalse(self._row(stored)["active"])
                r = self._post("restore", stored)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["affected"], 1)
                self.assertTrue(self._row(stored)["active"])
                # a pause goes with the bill when it is deleted for good
                self.assertEqual(
                    self._post("toggle", stored, disabled=True).status_code,
                    200)
                self._post("delete", stored)
                r = self._post("delete", stored, mode="purge")
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["affected"], 1)
                self.assertIsNone(self._row(stored))
                self.assertNotIn(stored,
                                 self._cfg().get("disabled_bills") or [])

    def test_an_edit_lands_on_the_bill(self):
        for shape, (clean, stored) in STORED_SHAPES.items():
            with self.subTest(shape):
                self._make(clean, stored)
                r = self.client.post("/api/bills/save", json={
                    "payee": stored, "orig_payee": stored, "amount": 35,
                    "cadence": "MONTHLY:1"})
                self.assertEqual(r.status_code, 200, r.text)
                rows = self._sql("SELECT payee, amount FROM bills WHERE id=%s",
                                 (bills._slug(clean),))
                self.assertEqual(len(rows), 1)
                self.assertEqual(abs(rows[0]["amount"]), 35)

    def test_a_name_no_bill_holds_still_answers_as_before(self):
        self.assertEqual(self._post("toggle", "No Such Bill",
                                    disabled=True).status_code, 404)
        r = self._post("delete", "No Such Bill")
        self.assertEqual((r.status_code, r.json()["affected"]), (200, 0))
        r = self._post("restore", "No Such Bill")
        self.assertEqual((r.status_code, r.json()["affected"]), (200, 0))
        self.assertEqual(self.client.get(
            "/api/bills/bill", params={"payee": "No Such Bill"}).status_code,
            404)


if __name__ == "__main__":
    unittest.main()
