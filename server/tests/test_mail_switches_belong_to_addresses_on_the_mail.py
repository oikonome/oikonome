"""A mail switch belongs to an address on the household's mail.

The per-address switches (which kinds of mail, plain text) are kept for
the household's mail list and the people who sign in, and nobody else:

* an address taken off the list, that signs in nowhere here, loses its
  switches with it — nothing reads them again, and kept they would take
  places in the limit every switch shares;
* the owner cannot set a switch for an address that is neither on the
  list nor signs in (putting one back to how it starts stores nothing, and
  stays allowed);
* a person whose address changes carries their own switches to the new
  address, replacing what was stored there, never merged with it;
* a removal sent after a confirm that said others stay on the list is
  refused when, by the time it is saved, it would empty the list: an
  empty list mails everyone who signs in, and nobody was asked about that.
"""

import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget
from oikonome.notify import email_prefs

from .util import _ensure_db

PW = "correct-horse-battery"
MEMBER_PW = "family-member-pass"


class MovingChoicesReplacesWhatTheNewAddressHeld(unittest.TestCase):
    def test_the_moved_choices_replace_the_new_addresss(self):
        cfg = {"email_prefs": {"daily": ["new@x.dev"],
                               "alerts": ["old@x.dev"],
                               "plain": ["new@x.dev"]}}
        email_prefs.move(cfg, "old@x.dev", "new@x.dev")
        self.assertEqual(cfg["email_prefs"], {"alerts": ["new@x.dev"]})

    def test_a_person_with_no_choices_brings_the_defaults(self):
        cfg = {"email_prefs": {"monthly": ["new@x.dev"]}}
        email_prefs.move(cfg, "old@x.dev", "new@x.dev")
        self.assertNotIn("email_prefs", cfg)


class TheDoorKeepsSwitchesToTheMail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.owner = TestClient(self.app)
        self.owner_email = f"own-{uuid.uuid4().hex[:8]}@example.dev"
        self.owner.post("/api/signup", data={"email": self.owner_email,
                                             "password": PW})
        self.owner.post("/api/auth/elevate", json={"password": PW})
        self.tid = self.owner.get("/api/me").json()["tenant_id"]

    def _cfg(self, **put):
        conn = tenancy.tenant_connect(self.tid)
        try:
            if put:
                with budget.config_txn(conn) as cfg:
                    cfg.update(put)
            return budget.load_config(conn)
        finally:
            conn.close()

    def _set(self, address, kind, on):
        return self.owner.post("/api/settings", json={"email_prefs_set": {
            "address": address, "kind": kind, "on": on}})

    def _claim(self):
        r = self.owner.post("/api/invites", json={
            "label": "partner", "role": "member", "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["url"].rsplit("token=", 1)[1]
        email = f"member-{uuid.uuid4().hex[:8]}@example.dev"
        got = TestClient(self.app).post("/api/invite/claim", json={
            "token": token, "email": email, "password": MEMBER_PW})
        self.assertEqual(got.status_code, 200, got.text)
        return email

    def test_an_address_taken_off_the_list_takes_its_switches(self):
        self._cfg(email_recipients=["kept@example.dev", "gone@example.dev"])
        self.assertEqual(self._set("gone@example.dev", "daily", False)
                         .status_code, 200)
        self.assertEqual(self._set("gone@example.dev", "plain", True)
                         .status_code, 200)
        self.assertEqual(self._set("kept@example.dev", "monthly", False)
                         .status_code, 200)
        r = self.owner.post("/api/settings", json={
            "email_recipients_removed": ["gone@example.dev"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._cfg().get("email_prefs"),
                         {"monthly": ["kept@example.dev"]})

    def test_a_member_taken_off_the_list_keeps_theirs(self):
        member = self._claim()
        self._cfg(email_recipients=[member, "kept@example.dev"])
        self.assertEqual(self._set(member, "plain", True).status_code, 200)
        r = self.owner.post("/api/settings", json={
            "email_recipients_removed": [member]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._cfg().get("email_prefs"),
                         {"plain": [member]})

    def test_switches_left_behind_earlier_stop_counting(self):
        # stored before addresses took their switches with them
        self._cfg(email_prefs={"daily": [f"old{i}@example.dev"
                                         for i in range(40)]},
                  email_recipients=["kept@example.dev"])
        r = self._set("kept@example.dev", "daily", False)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._cfg().get("email_prefs"),
                         {"daily": ["kept@example.dev"]})

    def test_no_switch_for_an_address_not_on_the_mail(self):
        r = self._set("stranger@example.dev", "daily", False)
        self.assertEqual(r.status_code, 400, r.text)
        r = self._set("stranger@example.dev", "plain", True)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIsNone(self._cfg().get("email_prefs"))
        # back to how it starts: nothing to store, nothing refused
        r = self._set("stranger@example.dev", "daily", True)
        self.assertEqual(r.status_code, 200, r.text)
        # the owner's own address and a member's are on the mail
        member = self._claim()
        self.assertEqual(self._set(member, "monthly", False).status_code, 200)
        self.assertEqual(self._set(self.owner_email, "alerts", False)
                         .status_code, 200)

    def test_a_removal_that_would_empty_the_list_after_a_confirm_that_said_otherwise_is_refused(self):
        # the confirm was worded from a list of two; another device took
        # the other address off before this save
        self._cfg(email_recipients=["last@example.dev"])
        r = self.owner.post("/api/settings", json={
            "email_recipients_removed": ["last@example.dev"],
            "only_if_recipients_remain": True})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._cfg().get("email_recipients"),
                         ["last@example.dev"])

    def test_a_removal_that_leaves_others_goes_through(self):
        self._cfg(email_recipients=["a@example.dev", "b@example.dev"])
        r = self.owner.post("/api/settings", json={
            "email_recipients_removed": ["a@example.dev"],
            "only_if_recipients_remain": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._cfg().get("email_recipients"),
                         ["b@example.dev"])

    def test_without_the_flag_the_last_address_comes_off_as_before(self):
        self._cfg(email_recipients=["last@example.dev"])
        r = self.owner.post("/api/settings", json={
            "email_recipients_removed": ["last@example.dev"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self._cfg().get("email_recipients"))


if __name__ == "__main__":
    unittest.main()
