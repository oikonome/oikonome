"""A hand-made card's or loan's typed balance is the amount owed, whatever
sign was typed.

What breaks if these fail: a card's balance is stored as what is owed, and
every total takes it off. Someone used to a tool that shows an owed card as
a negative number types "-1200" for a card owing 1,200: stored as typed,
the Financial accounts total would go UP by 1,200 where it should go down,
and the debt plan would see no card to pay (docs/guides/accounts.md, "Balances and
the forecast")."""

import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import reporting
from oikonome.web import bulk_import

from .util import TODAY, _ensure_db


class TypedLiabilityBalanceIsOwed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        r = cls.client.post("/api/signup", data={
            "email": f"owed-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tenant = cls.client.get("/api/me").json()["tenant_id"]

    def _stored(self, aid):
        conn = tenancy.tenant_connect(self.tenant)
        try:
            r = conn.execute(
                "SELECT balance_current, balance_available FROM accounts"
                " WHERE id=%s", (aid,)).fetchone()
            return r["balance_current"], r["balance_available"]
        finally:
            conn.close()

    def _total(self):
        conn = tenancy.tenant_connect(self.tenant)
        try:
            return reporting.compute_networth(
                conn, today=TODAY)["current_total"]
        finally:
            conn.close()

    def _add(self, name, kind, balance):
        r = self.client.post("/api/accounts/add", json={
            "name": name, "kind": kind, "balance": balance})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["account_id"]

    def test_a_card_added_at_a_negative_balance_lowers_the_total(self):
        before = self._total()
        aid = self._add("Lantern Card", "credit/credit card", -1200)
        self.assertEqual(self._stored(aid)[0], 1200.0)
        self.assertEqual(round(self._total() - before, 2), -1200.0)

    def test_a_loan_added_at_a_negative_balance_is_stored_as_owed(self):
        aid = self._add("Orchard Loan", "loan/auto", "-7000")
        self.assertEqual(self._stored(aid)[0], 7000.0)

    def test_a_card_balance_edited_to_a_negative_is_stored_as_owed(self):
        aid = self._add("Pier Card", "credit/credit card", 300)
        r = self.client.post("/api/accounts/balance", json={
            "account_id": aid, "balance": -450.25})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(aid), (450.25, None))

    def test_the_form_doors_store_a_card_as_owed(self):
        r = self.client.post("/accounts/add", data={
            "name": "Quay Card", "kind": "credit/credit card",
            "balance": "-75"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        conn = tenancy.tenant_connect(self.tenant)
        try:
            aid = conn.execute("SELECT id FROM accounts WHERE name=%s",
                               ("Quay Card",)).fetchone()["id"]
        finally:
            conn.close()
        self.assertEqual(self._stored(aid)[0], 75.0)
        r = self.client.post("/accounts/balance", data={
            "account_id": aid, "balance": "-90"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(self._stored(aid), (90.0, None))
        # a blank still clears the balance, as it always has on this door
        r = self.client.post("/accounts/balance", data={
            "account_id": aid, "balance": ""}, follow_redirects=False)
        self.assertEqual(self._stored(aid), (None, None))

    def test_an_overdrawn_bank_account_keeps_its_minus(self):
        aid = self._add("Reed Checking", "depository/checking", -60)
        self.assertEqual(self._stored(aid)[0], -60.0)
        r = self.client.post("/api/accounts/balance", json={
            "account_id": aid, "balance": -35})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(aid), (-35.0, -35.0))

    def test_a_card_has_no_available_figure_from_a_typed_balance(self):
        """What is owed is not credit left: the available figure of a card
        or loan is the lender's, and a typed balance does not know it. The
        integrations and the assistant serve that column as "available"."""
        aid = self._add("Sorrel Card", "credit/credit card", 800)
        self.assertEqual(self._stored(aid), (800.0, None))
        conn = tenancy.tenant_connect(self.tenant)
        try:
            # a row an earlier build wrote loses the figure at the next
            # typed balance
            conn.execute("UPDATE accounts SET balance_available=800 "
                         "WHERE id=%s", (aid,))
            conn.commit()
        finally:
            conn.close()
        r = self.client.post("/api/accounts/balance", json={
            "account_id": aid, "balance": 1200})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(aid), (1200.0, None))
        loan = self._add("Tansy Loan", "loan/auto", 5000)
        r = self.client.post("/api/accounts/balance", json={
            "account_id": loan, "balance": 4800})
        self.assertEqual(self._stored(loan), (4800.0, None))

    def _classify(self, aid, kind, form=False):
        if form:
            r = self.client.post("/accounts/classify", data={
                "account_id": aid, "kind": kind}, follow_redirects=False)
            self.assertEqual(r.status_code, 303, r.text)
        else:
            r = self.client.post("/api/accounts/classify", json={
                "account_id": aid, "kind": kind})
            self.assertEqual(r.status_code, 200, r.text)

    def test_an_account_made_a_card_later_reads_its_balance_as_owed(self):
        """The type can change after the balance was typed: an overdrawn
        hand-made bank account turned into a card owes that money, and
        keeps no available figure."""
        for form in (False, True):
            aid = self._add(f"Umber Account {form}", "depository/checking",
                            -20)
            r = self.client.post("/api/accounts/balance", json={
                "account_id": aid, "balance": -500})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self._stored(aid), (-500.0, -500.0))
            before = self._total()
            self._classify(aid, "credit/credit card", form)
            self.assertEqual(self._stored(aid), (500.0, None))
            self.assertAlmostEqual(self._total(), before, places=2)
            # one kind of debt to another changes nothing
            self._classify(aid, "loan/auto", form)
            self.assertEqual(self._stored(aid), (500.0, None))

    def test_a_card_made_a_bank_account_later_keeps_the_figure_typed(self):
        """A kind picked by mistake and put right: the figure typed stays
        as typed, and is never turned into an overdraft."""
        for form in (False, True):
            aid = self._add(f"Vetch Card {form}", "credit/credit card", 500)
            self._classify(aid, "depository/checking", form)
            self.assertEqual(self._stored(aid)[0], 500.0)
            # one kind of bank account to another changes nothing
            self._classify(aid, "depository/savings", form)
            self.assertEqual(self._stored(aid)[0], 500.0)

    def test_the_one_reading_of_a_typed_balance(self):
        self.assertEqual(bulk_import.typed_balance("credit", -5.0), 5.0)
        self.assertEqual(bulk_import.typed_balance("loan", -5.0), 5.0)
        self.assertEqual(bulk_import.typed_balance("credit", 5.0), 5.0)
        self.assertEqual(bulk_import.typed_balance("depository", -5.0), -5.0)
        self.assertEqual(bulk_import.typed_balance("investment", -5.0), -5.0)
        self.assertIsNone(bulk_import.typed_balance("credit", None))
        # no minus sign on a zero
        self.assertEqual(str(bulk_import.typed_balance("credit", -0.0)), "0.0")


if __name__ == "__main__":
    unittest.main()
