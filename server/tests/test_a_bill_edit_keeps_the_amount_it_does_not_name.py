"""An edit of a bill (POST /api/bills/save with `orig_payee`) that leaves
the amount out keeps the amount stored now: the edit forms send only what
the person changed, so a pin or a cap saved from a form opened earlier
never puts back an amount that has moved since."""

import unittest
import uuid

from oikonome.db import tenancy

from .test_api_bills_manage import _make_client
from .util import seed_accounts, write_config


class AnEditWithoutAnAmount(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = _make_client()
        cls.client.post("/api/signup", data={
            "email": f"keep-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()

    def _add(self, payee, **over):
        r = self.client.post("/api/bills/save", json={
            "payee": payee, "amount": 730, "cadence": "MONTHLY:1",
            "next_due": "2031-04-03", "cap": 2, **over})
        self.assertEqual(r.status_code, 200, r.text)

    def _bill(self, payee):
        return self.client.get("/api/bills/bill",
                               params={"payee": payee}).json()

    def test_a_pin_keeps_the_amount_cadence_and_cap_stored_now(self):
        self._add("Harbor Rent")
        # another member's edit, after this form was opened
        r = self.client.post("/api/bills/save", json={
            "payee": "Harbor Rent", "orig_payee": "Harbor Rent",
            "amount": 790, "cadence": "MONTHLY:2", "cap": 5})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post("/api/bills/save", json={
            "payee": "Harbor Rent", "orig_payee": "Harbor Rent",
            "income": False, "show_today": True})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill("Harbor Rent")
        self.assertEqual((b["amount"], b["cadence"], b["cap"],
                          b["show_today"], b["next_due"]),
                         (790, "MONTHLY:2", 5, True, "2031-04-03"))

    def test_a_long_interval_stays_what_it_is(self):
        for cadence in ("DAILY:365", "DAILY:241", "WEEKLY:260"):
            with self.subTest(cadence=cadence):
                payee = f"Dues {cadence.replace(':', ' ')}"
                self._add(payee, cadence=cadence, cap=None)
                r = self.client.post("/api/bills/save", json={
                    "payee": payee, "orig_payee": payee,
                    "income": False, "show_today": True})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(self._bill(payee)["cadence"], cadence)

    def test_a_rename_keeps_the_amount_and_the_direction(self):
        self._add("Lantern Payroll", amount=910, income=True, cap=None)
        r = self.client.post("/api/bills/save", json={
            "payee": "Lantern Works", "orig_payee": "Lantern Payroll"})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill("Lantern Works")
        self.assertEqual((b["amount"], b["income"]), (910, True))

    def test_an_add_still_needs_one_and_a_blank_is_refused(self):
        self.assertEqual(self.client.post("/api/bills/save", json={
            "payee": "Nameless Dues"}).status_code, 400)
        self._add("Cedar Gym")
        for blank in ("", None, 0, -4):
            r = self.client.post("/api/bills/save", json={
                "payee": "Cedar Gym", "orig_payee": "Cedar Gym",
                "amount": blank})
            self.assertEqual(r.status_code, 400, blank)
        self.assertEqual(self._bill("Cedar Gym")["amount"], 730)


if __name__ == "__main__":
    unittest.main()
