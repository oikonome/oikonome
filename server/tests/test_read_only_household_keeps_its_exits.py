"""A household held read-only keeps every way OUT.

Read-only stops writes to the household's money; it must never trap the
people in it. Deleting the account, a member leaving, the owner removing a
member or making them view-only, revoking a script token or support
access, unlinking a bank, deleting a webhook and muting an alert all only
take something away, so they stay open while ordinary writes answer 402.
A change that GRANTS something (a member promoted to editor) is still
refused.

The exits are one declared table of exact (method, path) pairs
(permissions.READ_ONLY_EXITS). The inventory half below pins that every
mutating route under the path families that hold the exits is
either in that table or deliberately left gated, so a new door under a
family can never skip the read-only gate without somebody deciding it
should.
"""

import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.web import permissions

from .util import _ensure_db, all_routes

PW = "correct-horse-battery"
MEMBER_PW = "family-member-pass"

# Mutating doors under the families that hold the exits
# that are NOT exits themselves, each with the reason. Empty today: every
# door under those families is listed in the table on purpose. A new door
# lands in neither and fails the inventory below.
DELIBERATELY_GATED: dict[str, str] = {}

# the path families the read-only gate matched by prefix before the table
OLD_FAMILIES = ("/api/logout", "/api/export", "/api/auth", "/api/stepup",
                "/api/recovery/cancel-pending", *permissions.SELF_WRITE_OK)


class ReadOnlyHouseholdExitsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.appmod = appmod
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.owner = TestClient(self.app)
        self.email = f"exit-{uuid.uuid4().hex[:8]}@example.dev"
        self.owner.post("/api/signup", data={"email": self.email,
                                             "password": PW})
        self.owner.post("/api/auth/elevate", json={"password": PW})
        r = self.owner.post("/api/invites", json={
            "label": "partner", "role": "member", "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["url"].rsplit("token=", 1)[1]
        self.member = TestClient(self.app)
        member_email = f"exit-m-{uuid.uuid4().hex[:8]}@example.dev"
        got = self.member.post("/api/invite/claim", json={
            "token": token, "email": member_email, "password": MEMBER_PW})
        self.assertEqual(got.status_code, 200, got.text)
        users = self.owner.get("/api/users").json()["users"]
        self.member_id = next(u["id"] for u in users
                              if u["email"] == member_email)
        minted = self.owner.post("/api/tokens", json={
            "name": "collector", "scope": "push", "password": PW})
        self.assertEqual(minted.status_code, 200, minted.text)
        self.token_id = minted.json()["id"]
        blocked = mock.patch.object(self.appmod, "_billing_write_blocked",
                                    return_value=True)
        blocked.start()
        self.addCleanup(blocked.stop)

    def test_the_owner_deletes_the_account_while_read_only(self):
        r = self.owner.post("/api/auth/elevate", json={"password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.owner.post("/api/account/delete", data={})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_owner_removes_a_member_while_read_only(self):
        r = self.owner.request("DELETE", f"/api/users/{self.member_id}",
                               json={"password": PW})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_owner_limits_a_member_but_cannot_promote_one(self):
        up = self.owner.post(f"/api/users/{self.member_id}/role",
                             json={"role": "member", "password": PW})
        self.assertEqual(up.status_code, 402, up.text)
        down = self.owner.post(f"/api/users/{self.member_id}/role",
                               json={"role": "viewer", "password": PW})
        self.assertEqual(down.status_code, 200, down.text)

    def test_the_owner_revokes_a_token_and_support_access_while_read_only(
            self):
        r = self.owner.post("/api/tokens/revoke",
                            json={"id": self.token_id, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.owner.post("/api/support-access/revoke", json={})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_member_leaves_while_read_only(self):
        r = self.member.post("/api/auth/elevate",
                             json={"password": MEMBER_PW})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.member.post("/api/account/leave", data={})
        self.assertNotEqual(r.status_code, 402, r.text)
        self.assertLess(r.status_code, 300, r.text)

    def test_a_bank_is_disconnected_from_its_account_while_read_only(self):
        """The account panel's own disconnect is the same way out as the
        connection's; the door's other modes are ordinary writes."""
        from oikonome.db import tenancy

        from .util import seed_accounts
        tid = self.owner.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            aid, item = conn.execute(
                "SELECT id, item_id FROM accounts WHERE id='chk'"
            ).fetchone().values()
            conn.execute("UPDATE items SET aggregator='mx', status='ok' "
                         "WHERE id=%s", (item,))
            for mode in ("hide", "purge", "disconnect_purge"):
                r = self.owner.post(f"/api/accounts/{aid}/remove",
                                    json={"mode": mode})
                self.assertEqual(r.status_code, 402, (mode, r.text))
            r = self.owner.post(f"/api/accounts/{aid}/remove",
                                json={"mode": "disconnect"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(conn.execute(
                "SELECT status FROM items WHERE id=%s",
                (item,)).fetchone()["status"], "archived")
        finally:
            conn.close()

    def test_a_bank_whose_id_holds_a_slash_is_disconnected_while_read_only(
            self):
        """An id can be the feed's own path; both unlinking doors reach it."""
        from urllib.parse import quote

        from oikonome.db import tenancy
        tid = self.owner.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            for item in ("feed/org-1", "feed/org-2"):
                conn.execute(
                    "INSERT INTO items (id, aggregator, institution_name,"
                    " status) VALUES (%s, 'mx', 'Sample Bank', 'ok')", (item,))
                conn.execute(
                    "INSERT INTO accounts (id, item_id, name, type) VALUES"
                    " (%s, %s, 'Everyday', 'depository')",
                    (f"{item}/acct", item))
            r = self.owner.post(
                f"/api/connections/{quote('feed/org-1', safe='')}/disconnect")
            self.assertEqual(r.status_code, 200, r.text)
            door = f"/api/accounts/{quote('feed/org-2/acct', safe='')}/remove"
            for mode in ("hide", "purge", "disconnect_purge"):
                r = self.owner.post(door, json={"mode": mode})
                self.assertEqual(r.status_code, 402, (mode, r.text))
            r = self.owner.post(door, json={"mode": "disconnect"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual([r["status"] for r in conn.execute(
                "SELECT status FROM items WHERE id LIKE 'feed/%'"
                " ORDER BY id").fetchall()], ["archived", "archived"])
        finally:
            conn.close()

    def test_an_ordinary_write_is_still_refused(self):
        r = self.owner.post("/api/accounts/classify", json={})
        self.assertEqual(r.status_code, 402, r.text)
        r = self.owner.post("/api/invites", json={
            "label": "x", "role": "viewer", "password": PW})
        self.assertEqual(r.status_code, 402, r.text)
        r = self.owner.post("/api/support-access", json={
            "hours": 1, "password": PW})
        self.assertEqual(r.status_code, 402, r.text)

    def test_an_emailed_mute_works_while_read_only_and_a_category_does_not(
            self):
        from oikonome.notify import mailact
        tid = self.owner.get("/api/me").json()["tenant_id"]
        base = {"tenant_id": tid, "email": self.email, "target": "x",
                "value": ""}
        self.assertIsNone(mailact._standing({**base, "action": "mute"}))
        refused = mailact._standing({**base, "action": "cat"})
        self.assertEqual((refused or {}).get("state"), "blocked")


class ReadOnlyExitInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()
        import oikonome.web.app as appmod
        cls.appmod = appmod
        cls.routes = {}
        for r in all_routes(appmod.app):
            for m in set(r.methods) - {"GET", "HEAD", "OPTIONS"}:
                cls.routes[(m, r.path)] = r

    def test_every_exit_is_a_real_route(self):
        for method, path in permissions.READ_ONLY_EXITS:
            self.assertIn((method, path), self.routes, (method, path))

    def test_no_door_under_an_old_family_skips_the_gate_undecided(self):
        for (method, path) in self.routes:
            if not permissions.path_within(path, OLD_FAMILIES):
                continue
            listed = (method, path) in permissions.READ_ONLY_EXITS
            self.assertTrue(listed or f"{method} {path}" in DELIBERATELY_GATED,
                            f"{method} {path} is under a family that "
                            "holds read-only exits; list it in "
                            "permissions.READ_ONLY_EXITS or gate it here")

    def test_no_other_door_is_let_out_by_the_shape_of_its_path(self):
        """An exit whose id may span slashes matches at any depth, so a
        door beside it can read as one. Every other door is asked with ids
        that hold a slash and the exits' own last words."""
        import re
        slot = re.compile(r"\{[^{}/]+\}")
        words = {p.rsplit("/", 1)[1] for _, p in permissions.READ_ONLY_EXITS
                 if ":path}" in p}
        self.assertEqual(words, {"disconnect", "remove"})
        for (method, path) in self.routes:
            if (method, path) in permissions.READ_ONLY_EXITS:
                continue
            for word in ("x", *words):
                asked = slot.sub(lambda m: f"a/{word}" if ":path" in m[0]
                                 else word, path)
                self.assertFalse(permissions.read_only_exit(method, asked),
                                 f"{method} {path} asked as {asked}")

    def test_matching_is_exact(self):
        ok = self.appmod.billing_write_ok
        self.assertTrue(ok("POST", "/api/account/delete"))
        self.assertTrue(ok("DELETE", f"/api/users/{uuid.uuid4()}"))
        self.assertTrue(ok("POST", f"/api/users/{uuid.uuid4()}/notify"))
        for method, path in (("POST", "/api/account/delete/x"),
                             ("GET", "/api/account/delete"),
                             ("POST", "/api/auth/elevate/x"),
                             ("POST", "/api/auth/other"),
                             ("POST", "/api/testing/other"),
                             ("POST", "/api/export/other"),
                             ("DELETE", "/api/users/x/y"),
                             ("POST", "/api/users/x/notify/more"),
                             ("POST", "/api/users"),
                             ("POST", "/api/accounts/classify")):
            self.assertFalse(ok(method, path), (method, path))


if __name__ == "__main__":
    unittest.main()
