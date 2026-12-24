"""A household no longer let in can still end the support access it granted.

A support grant outlives every lockout: whoever runs the instance may use
it until it expires, whatever froze the household. Settings, where it is
ended, is behind the lockout, so two requests pass every one of them:
reading the grant's state and revoking it. Granting stays refused, and it
shares its path with the read, so what is open is the read and not the
path. Neither makes a lockout one that is escaped from inside the app."""

import os
import pathlib
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

import oikonome
from oikonome import ext, tenant_export
from oikonome.auth import sessions
from oikonome.db import tenancy
from oikonome.web import permissions, security

from .util import _ensure_db

PW = "correct-horse-battery"
ROOT = pathlib.Path(oikonome.__file__).parent.parent.parent


class LockedHouseholdSupportAccessTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.appmod = appmod

    def setUp(self):
        security._limiter._hits.clear()
        self.owner = TestClient(self.appmod.app)
        r = self.owner.post("/api/signup", data={
            "email": f"held-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = self.owner.get("/api/me").json()["tenant_id"]
        # an add-on's lockout with a way out, and one with none
        table = {**self.appmod.LOCKOUT_STATUSES,
                 "held": (402, "held", permissions.LOCKOUT_EXITS),
                 "shut": (403, "shut", ())}
        p = mock.patch.object(self.appmod, "LOCKOUT_STATUSES", table)
        p.start()
        self.addCleanup(p.stop)

    def _status(self, status):
        admin = tenancy.admin_connect()
        try:
            admin.execute("UPDATE tenants SET status = %s WHERE id = %s",
                          (status, self.tid))
        finally:
            admin.close()

    def _live(self):
        admin = tenancy.admin_connect()
        try:
            return tenant_export.has_live_consent(admin, self.tid)
        finally:
            admin.close()

    def _grant(self):
        """A grant made while the household was let in."""
        self._status("active")
        security._limiter._hits.clear()
        r = self.owner.post("/api/support-access",
                            json={"hours": 24, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(self._live())

    def test_the_grant_can_be_seen_and_ended_but_not_made(self):
        for status, (code, _, still_open) in \
                self.appmod.LOCKOUT_STATUSES.items():
            with self.subTest(status=status):
                self._grant()
                self._status(status)
                # the freeze itself ends no grant
                self.assertTrue(self._live())
                self.assertEqual(self.owner.get("/api/me").status_code, code)
                r = self.owner.get("/api/support-access")
                self.assertEqual(r.status_code, 200, r.text)
                self.assertTrue(r.json()["granted"])
                self.assertTrue(r.json()["can_revoke"])
                r = self.owner.post("/api/support-access/revoke", json={})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertFalse(self._live())
                r = self.owner.post("/api/support-access",
                                    json={"hours": 1, "password": PW})
                self.assertEqual(r.status_code, code, r.text)
                self.assertFalse(self._live())
                self.assertEqual(self.appmod.lockout_for(status)[2],
                                 still_open)

    def test_a_status_only_a_missing_add_on_names_is_no_different(self):
        self._grant()
        self._status("frozen_by_nobody")
        with mock.patch.object(ext.gate, "unknown_status_lockout",
                               lambda: (503, "unavailable", ()),
                               create=True):
            self.assertEqual(self.owner.get("/api/me").status_code, 503)
            self.assertEqual(self.owner.post("/api/support-access/revoke",
                                             json={}).status_code, 200)
        self.assertFalse(self._live())

    def test_ending_it_owes_no_second_factor(self):
        """Taking access away is the safe direction, locked out or not:
        where every account owes a factor, one that has none yet can still
        end the grant. Making one stays refused."""
        for status in ("active", "suspended"):
            with self.subTest(status):
                self._grant()
                self._status(status)
                with mock.patch.object(self.appmod, "_lacks_second_factor",
                                       return_value=True):
                    r = self.owner.post("/api/support-access/revoke", json={})
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertFalse(self._live())
                    r = self.owner.post("/api/support-access",
                                        json={"hours": 1, "password": PW})
                    self.assertEqual(r.status_code, 403, r.text)
                self.assertFalse(self._live())

    def test_a_viewer_sees_the_grant_and_cannot_end_it(self):
        self._grant()
        admin = tenancy.admin_connect()
        try:
            uid = admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash, role, "
                "verified_at) VALUES (%s, %s, 'x', 'viewer', now()) "
                "RETURNING id", (self.tid, f"v-{uuid.uuid4().hex[:8]}"
                                 "@example.dev")).fetchone()["id"]
            token = sessions.create_session(admin, uid, self.tid, "ua")
        finally:
            admin.close()
        viewer = TestClient(self.appmod.app)
        viewer.cookies.set(sessions.COOKIE_NAME, token)
        self._status("suspended")
        self.assertFalse(viewer.get("/api/support-access")
                         .json()["can_revoke"])
        self.assertEqual(viewer.post("/api/support-access/revoke",
                                     json={}).status_code, 403)
        self.assertTrue(self._live())


class LockedScreenRevokeButtonTests(unittest.TestCase):
    """The control every locked screen shows, web and phone alike: only
    while a grant is live, for whoever the server says may end it, and with
    no way to make one."""

    def test_both_clients_offer_the_owner_the_same_control(self):
        for rel in ("webapp/src/components/AccountExits.tsx",
                    "mobile/src/components/account-exits.tsx"):
            src = (ROOT / rel).read_text()
            i = src.index("export function SupportAccessExit(")
            body = src[i:src.index("\n}\n", i)]
            with self.subTest(rel):
                self.assertIn("if (!q.data?.granted || !q.data.can_revoke) "
                              "return null;", body)
                self.assertIn("supportAccessRevoke()", body)
                self.assertIn("revoke now", body)
                self.assertNotIn("supportAccessGrant", body)

    def test_the_products_own_locked_screens_show_it(self):
        web = (ROOT / "webapp/src/App.tsx").read_text()
        i = web.index("function LockoutPage(")
        self.assertIn("<SupportAccessExit />", web[i:web.index("\n}\n", i)])
        app = (ROOT / "mobile/src/app/(tabs)/_layout.tsx").read_text()
        for title in ("Your account has been suspended",
                      "This account is scheduled for deletion",
                      "Confirm your email to keep this account"):
            with self.subTest(title):
                i = app.index(f'<Lockout title="{title}"')
                self.assertIn("exit={<SupportAccessExit />}",
                              app[i:app.index("onOut={signOut} />", i)])


if __name__ == "__main__":
    unittest.main()
