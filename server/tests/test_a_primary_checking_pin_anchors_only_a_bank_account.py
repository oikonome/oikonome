"""The cash forecast starts from cash. A primary-checking pin anchors it
only while the pinned account is a bank account (depository): a pin left
on an account since made a card, a loan or an investment anchors nothing,
the forecast falls through to its own pick, and the accounts list says
why. Left honoured, the forecast would start from a card's available
credit — or from what a card owes — counted as money in the bank.

The pin doors refuse a pin on anything else, judged on the kind being
saved, and a restored archive carrying such a pin reads the same way.
"""

import csv
import io
import json
import os
import unittest
import uuid
import zipfile

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget, forecast
from oikonome.sync import restore

from .util import _ensure_db, make_db, seed_accounts, write_config


def _settings_zip(config: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=["config"])
        w.writeheader()
        w.writerow({"config": json.dumps(config)})
        z.writestr("tenant_settings.csv", s.getvalue())
    return buf.getvalue()


class APinOnAnAccountThatIsNoLongerABankAccount(unittest.TestCase):
    """Fixture: 'chk' holds 5,000; 'chk2' holds 120 and carries the pin."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current,balance_available) VALUES "
            "('chk2','it1','Everyday','depository','checking',120,120)")
        self.cfg = {"checking_account_id": "chk2"}

    def _retype(self, typ, sub, current, available):
        self.conn.execute(
            "UPDATE accounts SET type=%s, subtype=%s, balance_current=%s,"
            " balance_available=%s WHERE id='chk2'",
            (typ, sub, current, available))

    def _falls_back_and_says_why(self):
        acct, bal, _avail, unset = forecast.checking_pick(self.conn, self.cfg)
        self.assertEqual((acct, bal, unset), ("chk", 5000, False))
        self.assertEqual(forecast._checking_start(self.conn, self.cfg)[0],
                         5000)
        self.assertFalse(forecast.pinned_account_live(
            self.conn, self.cfg, "chk2"))
        self.assertFalse(forecast.pin_is_live(self.conn, self.cfg))
        self.assertEqual(
            forecast.pin_unused_reason(self.conn, self.cfg, acct),
            "not a bank account")

    def test_the_pin_anchors_while_it_is_a_bank_account(self):
        acct, bal, _avail, _unset = forecast.checking_pick(self.conn, self.cfg)
        self.assertEqual((acct, bal), ("chk2", 120))
        self.assertIsNone(forecast.pin_unused_reason(self.conn, self.cfg, acct))

    def test_a_pinned_savings_account_still_anchors(self):
        self._retype("depository", "savings", 120, 120)
        self.assertEqual(forecast.checking_pick(self.conn, self.cfg)[0], "chk2")

    def test_made_a_card_its_available_credit_is_not_the_starting_cash(self):
        # a card owing 1,300 with 8,700 of credit left
        self._retype("credit", "credit card", 1300, 8700)
        self._falls_back_and_says_why()

    def test_made_a_hand_kept_card_what_it_owes_is_not_the_starting_cash(self):
        self._retype("credit", "credit card", 1300, None)
        self._falls_back_and_says_why()

    def test_made_a_loan_it_anchors_nothing(self):
        self._retype("loan", "auto", 14000, None)
        self._falls_back_and_says_why()

    def test_made_an_investment_it_anchors_nothing(self):
        self._retype("investment", "brokerage", 62000, 62000)
        self._falls_back_and_says_why()

    def test_with_no_other_checking_there_is_no_starting_cash(self):
        """A card-only household has no checking the runway may start
        from; a pin on the card does not make one."""
        self.conn.execute("DELETE FROM accounts WHERE id='chk'")
        self._retype("credit", "credit card", 1300, 8700)
        self.assertEqual(forecast.checking_pick(self.conn, self.cfg),
                         (None, None, False, False))

    def test_a_pin_on_a_card_is_refused_in_words(self):
        why = forecast.pin_refusal(self.conn, self.cfg, "card")
        self.assertIsNotNone(why)
        self.assertIn("bank account", why)
        self.assertIsNone(forecast.pin_refusal(self.conn, self.cfg, "chk"))

    def test_the_refusal_judges_the_kind_being_saved(self):
        # the card being made a checking account in the same save may be
        # pinned; the checking account being made a card may not
        self.assertIsNone(forecast.pin_refusal_as(
            self.conn, self.cfg, "card", "depository"))
        self.assertIn("bank account", forecast.pin_refusal_as(
            self.conn, self.cfg, "chk", "credit"))

    def test_a_restored_pin_on_a_card_anchors_nothing(self):
        """The restore merge bypasses the pin doors: an archive whose pin
        names a card is kept as written and read by the same rule."""
        restore.restore_zip(self.conn, _settings_zip(
            {"checking_account_id": "card"}))
        cfg = budget.load_config(self.conn)
        self.assertEqual(cfg.get("checking_account_id"), "card")
        acct, bal, _avail, _unset = forecast.checking_pick(self.conn, cfg)
        self.assertEqual((acct, bal), ("chk", 5000))
        self.assertEqual(forecast.pin_unused_reason(self.conn, cfg, acct),
                         "not a bank account")
        # the walk itself starts from the bank account
        self.assertEqual(forecast._checking_start(self.conn, cfg)[0], 5000)


class ThePinDoorsRefuseAnythingButABankAccount(unittest.TestCase):
    def setUp(self):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        self.client = TestClient(appmod.app)
        self.client.post("/api/signup", data={
            "email": f"pin-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        self.tid = self.client.get("/api/me").json()["tenant_id"]
        conn = self._conn()
        try:
            conn.execute("DELETE FROM accounts")
            seed_accounts(conn)
        finally:
            conn.close()

    def _conn(self):
        return tenancy.tenant_connect(self.tid)

    def _pin(self):
        conn = self._conn()
        try:
            return budget.load_config(conn).get("checking_account_id")
        finally:
            conn.close()

    def _classify(self, account_id, kind, **more):
        return self.client.post("/api/accounts/classify", json={
            "account_id": account_id, "kind": kind, **more})

    def test_a_direct_pin_of_a_card_is_refused_and_nothing_is_saved(self):
        self._classify("chk", "depository/checking", primary_checking=True)
        r = self._classify("card", "credit/credit card",
                           primary_checking=True)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("bank account", r.json()["detail"])
        self.assertEqual(self._pin(), "chk")
        # the form door answers with the same rule
        r = self.client.post("/accounts/classify", data={
            "account_id": "card", "kind": "credit/credit card",
            "primary_checking": "1"}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertIn("bank", r.headers["location"])
        self.assertEqual(self._pin(), "chk")

    def test_pinning_while_making_it_a_card_is_refused_whole(self):
        r = self._classify("chk", "credit/credit card", primary_checking=True)
        self.assertEqual(r.status_code, 400, r.text)
        conn = self._conn()
        try:
            self.assertEqual(conn.execute(
                "SELECT type FROM accounts WHERE id='chk'").fetchone()["type"],
                "depository")
        finally:
            conn.close()

    def test_a_card_made_a_checking_account_may_be_pinned_in_the_same_save(self):
        r = self._classify("card", "depository/checking",
                           primary_checking=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._pin(), "card")

    def test_a_pinned_account_saved_as_a_card_hands_the_start_to_the_pick(self):
        """The editor leaves the switch out of a save that did not move
        it, so the pin stays on the account made a card. The accounts list
        then names the account the forecast really starts from and says
        why the pin is passed over."""
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO accounts (id,item_id,name,type,subtype,"
                "balance_current,balance_available) VALUES "
                "('chk2','it1','Everyday','depository','checking',120,120)")
        finally:
            conn.close()
        self._classify("chk2", "depository/checking", primary_checking=True)
        self.assertEqual(
            self.client.get("/api/accounts").json()["primary_checking_id"],
            "chk2")
        r = self._classify("chk2", "credit/credit card")
        self.assertEqual(r.status_code, 200, r.text)
        accts = self.client.get("/api/accounts").json()
        self.assertEqual(accts["primary_checking_id"], "chk")
        self.assertEqual(accts["primary_pin_unused"], "not a bank account")
        self.assertNotEqual(accts["ledger_checking_id"], "chk2")


if __name__ == "__main__":
    unittest.main()
