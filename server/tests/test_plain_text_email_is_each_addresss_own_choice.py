"""Plain-text mail is a choice each address makes for itself, kept beside
that address's other mail choices.

It is a FORMAT, not a kind of mail: turning it on must never leave an
address out of a send, and an unreadable stored value must mean "the
designed mail", never "no mail". A person sets it for their own address
through the door every role holds; the owner sets it for anyone on the
household's mail, which is how a recipient with no account gets it. It
follows a person whose address changes, goes when they leave, and
survives an export and a restore.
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
from oikonome.engine import budget
from oikonome.notify import email_prefs, mailstyle
from oikonome.sync import restore

from .util import _ensure_db, make_db, write_config

PW = "correct-horse-battery"
MEMBER_PW = "family-member-pass"
A = "pat@example.test"


class StoredBesideTheKinds(unittest.TestCase):
    def test_absent_means_the_designed_mail(self):
        self.assertFalse(email_prefs.wants_plain({}, A))
        self.assertEqual(email_prefs.view({}, A),
                         {"daily": True, "monthly": True, "yearly": True,
                          "alerts": True, "plain": False})

    def test_on_then_off_round_trips_to_nothing_stored(self):
        cfg = {}
        email_prefs.set_pref(cfg, " Pat@Example.test", "plain", True, cap=5)
        self.assertEqual(cfg["email_prefs"], {"plain": [A]})
        self.assertTrue(email_prefs.wants_plain(cfg, A))
        self.assertTrue(email_prefs.view(cfg, A)["plain"])
        email_prefs.set_pref(cfg, A, "plain", False, cap=5)
        self.assertNotIn("email_prefs", cfg)

    def test_it_is_not_a_kind_and_never_leaves_an_address_out(self):
        self.assertNotIn("plain", email_prefs.KINDS)
        cfg = {"email_prefs": {"plain": [A]}}
        for kind in email_prefs.KINDS + (None, "plain"):
            self.assertEqual(email_prefs.keep(cfg, [A, "b@example.test"],
                                              kind),
                             [A, "b@example.test"], kind)
            if kind:
                self.assertTrue(email_prefs.allows(cfg, A, kind), kind)
        self.assertEqual(email_prefs.row(cfg, A),
                         {k: True for k in email_prefs.KINDS})

    def test_a_kind_change_keeps_it_and_it_keeps_the_kinds(self):
        cfg = {}
        email_prefs.set_pref(cfg, A, "plain", True, cap=5)
        email_prefs.set_pref(cfg, A, "monthly", False, cap=5)
        self.assertEqual(cfg["email_prefs"], {"monthly": [A], "plain": [A]})
        email_prefs.set_pref(cfg, A, "monthly", True, cap=5)
        self.assertEqual(cfg["email_prefs"], {"plain": [A]})
        email_prefs.set_pref(cfg, A, "alerts", False, cap=5)
        email_prefs.set_pref(cfg, A, "plain", False, cap=5)
        self.assertEqual(cfg["email_prefs"], {"alerts": [A]})

    def test_the_list_is_bounded_like_the_others(self):
        cfg = {}
        email_prefs.set_pref(cfg, "a@example.test", "plain", True, cap=1)
        with self.assertRaises(OverflowError):
            email_prefs.set_pref(cfg, "b@example.test", "plain", True, cap=1)
        self.assertEqual(cfg["email_prefs"], {"plain": ["a@example.test"]})

    def test_any_unreadable_shape_reads_as_the_designed_mail(self):
        for bad in ("x", [A], {"plain": A}, {"plain": [1, None]},
                    {"plain": {A: True}}, None):
            cfg = {"theme": "light", "email_prefs": bad}
            self.assertFalse(email_prefs.wants_plain(cfg, A), bad)
            self.assertEqual(mailstyle.face_for(cfg, A), "light", bad)

    def test_a_changed_address_carries_it_and_a_departed_one_drops_it(self):
        cfg = {"email_prefs": {"plain": ["old@example.test"],
                               "alerts": ["other@example.test"]}}
        email_prefs.move(cfg, "Old@example.test", "new@example.test")
        self.assertEqual(cfg["email_prefs"],
                         {"plain": ["new@example.test"],
                          "alerts": ["other@example.test"]})
        email_prefs.without(cfg, "NEW@example.test")
        self.assertEqual(cfg["email_prefs"],
                         {"alerts": ["other@example.test"]})
        email_prefs.without(cfg, "other@example.test")
        self.assertNotIn("email_prefs", cfg)


class DoorTests(unittest.TestCase):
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
        self.owner_email = f"own-{uuid.uuid4().hex[:8]}@example.test"
        self.owner.post("/api/signup", data={"email": self.owner_email,
                                             "password": PW})
        self.owner.post("/api/auth/elevate", json={"password": PW})
        self.tid = self.owner.get("/api/me").json()["tenant_id"]

    def _claim(self, role):
        r = self.owner.post("/api/invites", json={
            "label": "partner", "role": role, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["url"].rsplit("token=", 1)[1]
        c = TestClient(self.app)
        email = f"{role}-{uuid.uuid4().hex[:8]}@example.test"
        got = c.post("/api/invite/claim", json={
            "token": token, "email": email, "password": MEMBER_PW})
        self.assertEqual(got.status_code, 200, got.text)
        return c, email

    def _stored(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return budget.load_config(conn).get("email_prefs")
        finally:
            conn.close()

    def _set(self, c, address, on, kind="plain"):
        return c.post("/api/settings", json={"email_prefs_set": {
            "address": address, "kind": kind, "on": on}})

    def test_every_role_sets_its_own_through_the_self_door(self):
        for role in ("member", "viewer"):
            c, email = self._claim(role)
            r = c.post("/api/me/email", json={"kind": "plain", "on": True})
            self.assertEqual(r.status_code, 200, (role, r.text))
            self.assertTrue(r.json()["prefs"]["plain"])
            self.assertTrue(r.json()["prefs"]["daily"])
            self.assertIn(email, self._stored()["plain"])
            self.assertTrue(
                c.get("/api/me").json()["daily_email"]["prefs"]["plain"])
            r = c.post("/api/me/email", json={"kind": "plain", "on": False})
            self.assertFalse(r.json()["prefs"]["plain"])
            self.assertNotIn(email, (self._stored() or {}).get("plain", []))

    def _list(self, addresses):
        conn = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(conn) as cfg:
                cfg["email_recipients"] = list(addresses)
        finally:
            conn.close()

    def test_the_owner_sets_it_for_any_listed_address(self):
        guest = "guest@example.test"
        self._list([guest])
        r = self._set(self.owner, guest.upper(), True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(), {"plain": [guest]})
        r = self._set(self.owner, self.owner_email, True)
        rows = {s["email"].lower(): s["prefs"] for s in
                r.json()["email_recipient_status"]}
        self.assertTrue(rows[self.owner_email]["plain"])
        self.assertTrue(rows[self.owner_email]["daily"])

    def test_the_owner_sets_it_for_a_member_from_the_roster(self):
        _, member = self._claim("member")
        users = self.owner.get("/api/users").json()["users"]
        uid = next(u["id"] for u in users if u["email"] == member)
        r = self.owner.post(f"/api/users/{uid}/notify", json={
            "email_pref": {"kind": "plain", "on": True}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["notify"]["email_prefs"]["plain"])
        self.assertEqual(self._stored(), {"plain": [member]})

    def test_nobody_else_sets_it_for_another_address(self):
        c, member = self._claim("member")
        r = self._set(c, self.owner_email, True)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self._set(c, member, True).status_code, 200)
        self.assertEqual(self._stored(), {"plain": [member]})

    def test_only_true_or_false_is_accepted(self):
        for bad in ("yes", 1, None, "plain"):
            r = self._set(self.owner, self.owner_email, bad)
            self.assertEqual(r.status_code, 400, (bad, r.text))
            r = self.owner.post("/api/me/email",
                                json={"kind": "plain", "on": bad})
            self.assertEqual(r.status_code, 400, (bad, r.text))
        for kind in ("html", "text", "Plain", ""):
            r = self._set(self.owner, self.owner_email, True, kind=kind)
            self.assertEqual(r.status_code, 400, (kind, r.text))
        self.assertIsNone(self._stored())

    def test_a_full_mail_list_leaves_room_for_every_member(self):
        """Members who are not on the household's list still get mail
        about their own sign-in, so the limit covers a full list AND a
        full household, and refuses only past both. A switch belongs to
        an address on the mail, so only those addresses take a place."""
        from oikonome.auth import invites
        from oikonome.web import mailguard
        room = mailguard.MAX_RECIPIENTS + invites.MEMBER_CAP
        guests = [f"r{i}@example.test"
                  for i in range(mailguard.MAX_RECIPIENTS)]
        self._list(guests)
        conn = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(conn) as cfg:
                cfg["email_prefs"] = {"plain": list(guests)}
        finally:
            conn.close()
        r = self._set(self.owner, self.owner_email, True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(self.owner_email, self._stored()["plain"])
        self.assertEqual(len(self._stored()["plain"]), len(guests) + 1)
        # the limit itself, past a full list and a full household
        cfg = {}
        for i in range(room):
            email_prefs.set_pref(cfg, f"m{i}@example.test", "plain", True,
                                 cap=room)
        with self.assertRaises(OverflowError):
            email_prefs.set_pref(cfg, "onemore@example.test", "plain", True,
                                 cap=room)

    def test_the_owner_and_a_full_list_can_each_turn_a_kind_off(self):
        """The owner is mailed without being on the list, so a full list
        is one row more than the list's own limit. Every row can untick
        the same kind."""
        from oikonome.web import mailguard
        guests = [f"r{i}@example.test"
                  for i in range(mailguard.MAX_RECIPIENTS)]
        self._list(guests)
        for kind in email_prefs.KINDS:
            for address in guests + [self.owner_email]:
                r = self._set(self.owner, address, False, kind=kind)
                self.assertEqual(r.status_code, 200,
                                 (kind, address, r.text))
            self.assertEqual(len(self._stored()[kind]), len(guests) + 1)

    def test_it_is_not_a_household_setting(self):
        """The format is stored per address only: a household key for it
        would be a second answer to the same question."""
        r = self.owner.post("/api/settings", json={"email_format": "plain"})
        self._set(self.owner, self.owner_email, True)
        conn = tenancy.tenant_connect(self.tid)
        try:
            cfg = budget.load_config(conn)
        finally:
            conn.close()
        self.assertNotIn("email_format", cfg, r.text)


def _zip(config: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=["config"])
        w.writeheader()
        w.writerow({"config": json.dumps(config)})
        z.writestr("tenant_settings.csv", s.getvalue())
    return buf.getvalue()


class TravelsTests(unittest.TestCase):
    def test_the_export_scrub_keeps_it(self):
        prefs = {"plain": ["token.holder@example.test"]}
        self.assertEqual(restore.scrub_config({"email_prefs": prefs})
                         ["email_prefs"], prefs)

    def test_a_restore_keeps_it_and_drops_what_is_not_an_address_list(self):
        conn = make_db()
        try:
            write_config(conn)
            restore.restore_zip(conn, _zip({"email_prefs": {
                "plain": [" Pat@Example.test", 7, ""],
                "yearly": ["p@example.test"], "hourly": ["x@example.test"]}}))
            self.assertEqual(budget.load_config(conn).get("email_prefs"),
                             {"plain": [A], "yearly": ["p@example.test"]})
        finally:
            conn.close()

    def test_a_restore_bounds_the_list_and_normalises_each_address(self):
        many = [f" Reader{i}@Example.test " for i in range(
            restore._SHAPE_ENTRY_CAP + 5)]
        kept, lost = restore._email_prefs({"plain": many + ["x" * 400]})
        self.assertEqual(set(kept), {"plain"})
        self.assertEqual(len(kept["plain"]), restore._SHAPE_ENTRY_CAP)
        self.assertIn("reader0@example.test", kept["plain"])
        self.assertEqual(kept["plain"], sorted(set(kept["plain"])))
        self.assertEqual(lost, 6)

    def test_an_unknown_key_beside_it_is_dropped_without_losing_it(self):
        kept, lost = restore._email_prefs({
            "plain": [A], "html": [A], "format": "plain", "daily": "x"})
        self.assertEqual(kept, {"plain": [A]})
        self.assertEqual(lost, 3)


if __name__ == "__main__":
    unittest.main()
