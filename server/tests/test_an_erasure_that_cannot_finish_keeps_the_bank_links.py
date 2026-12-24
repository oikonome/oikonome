"""An erasure that will not reach its end takes no bank link with it.

Removing an Item at Plaid cannot be undone, and an erasure does it before
the rows go. So:

* with the billing add-on registered but not loaded, no row may be deleted
  (nothing could archive the billing record), so every erasure door stops
  before the first link is released. The operator's changes nothing; the
  owner's is recorded as a deletion that is due, and the nightly purge
  finishes it once the add-on loads;
* when the rows fail to go after the release, the household still standing
  shows the removed banks as gone, not as connected;
* a release MX did not carry out leaves the MX user's id on record, since
  the settings row that held it is deleted next.
"""

import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome import erasure, ext
from oikonome.db import tenancy
from oikonome.engine import budget
from oikonome.jobs import plaid_links, worker
from oikonome.sync import mx, plaid

from .util import _ensure_db, make_db

PW = "correct-horse-battery"


def _admin_row(sql, params):
    admin = tenancy.admin_connect()
    try:
        return admin.execute(sql, params).fetchone()
    finally:
        admin.close()


def _bank(tid) -> str:
    """A connected bank on the household; returns its Item id."""
    iid = f"it-{uuid.uuid4().hex[:10]}"
    conn = tenancy.tenant_connect(tid)
    try:
        conn.execute("INSERT INTO items (id, aggregator, institution_name, "
                     "access_token) VALUES (%s,'plaid','Test Bank','tok')",
                     (iid,))
    finally:
        conn.close()
    admin = tenancy.admin_connect()
    try:
        admin.execute("INSERT INTO plaid_item_ledger (item_id) VALUES (%s) "
                      "ON CONFLICT DO NOTHING", (iid,))
    finally:
        admin.close()
    return iid


def _bank_status(tid, iid):
    conn = tenancy.tenant_connect(tid)
    try:
        return conn.execute("SELECT status, archived_reason, access_token "
                            "FROM items WHERE id=%s", (iid,)).fetchone()
    finally:
        conn.close()


class _Doors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.appmod = appmod

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.addCleanup(ext.set_gate, None)

    def _household(self):
        c = TestClient(self.appmod.app, raise_server_exceptions=False)
        email = f"er-{uuid.uuid4().hex[:10]}@example.dev"
        r = c.post("/api/signup", data={"email": email, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        tid = str(_admin_row("SELECT tenant_id FROM users WHERE email=%s",
                             (email,))["tenant_id"])
        return c, email, tid

    def _console(self):
        env = mock.patch.dict(os.environ,
                              {"OIKONOME_ADMIN_TOKEN": "op-token-" + "x" * 24})
        env.start()
        self.addCleanup(env.stop)
        c = TestClient(self.appmod.app, raise_server_exceptions=False)
        r = c.post("/admin/console/login",
                   data={"token": os.environ["OIKONOME_ADMIN_TOKEN"]},
                   follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        return c

    def _spies(self):
        """Every irreversible call an erasure makes outside."""
        out = []
        for mod, name in ((plaid, "release_tenant_items"),
                          (mx, "release_tenant_user"),
                          (plaid_links, "hand_back_open_sessions")):
            p = mock.patch.object(mod, name)
            out.append(p.start())
            self.addCleanup(p.stop)
        return out

    def _removed_at_plaid(self, iid):
        """`release_external` as it leaves things: the Item is gone at
        Plaid and stamped, its row still holds the token."""
        def release(_tid):
            admin = tenancy.admin_connect()
            try:
                admin.execute("UPDATE plaid_item_ledger SET removed_at=now() "
                              "WHERE item_id=%s", (iid,))
            finally:
                admin.close()
            return {"plaid_items": 1, "released": "none", "mx_user": "none"}
        return mock.patch.object(erasure, "release_external",
                                 side_effect=release)

    def assertBankGone(self, tid, iid):
        row = _bank_status(tid, iid)
        self.assertEqual((row["status"], row["archived_reason"],
                          row["access_token"]),
                         ("archived", "plaid-gone", None))


class WithTheAddOnNotLoaded(_Doors):

    def _closed(self):
        ext.set_gate(ext._FailClosedGate())

    def test_the_release_itself_refuses_first(self):
        spies = self._spies()
        self._closed()
        with self.assertRaises(ext.GateUnavailable):
            erasure.release_external(str(uuid.uuid4()))
        for s in spies:
            s.assert_not_called()

    def _asked_during_the_outage(self):
        c, email, tid = self._household()
        spies = self._spies()
        self._closed()
        r = c.post("/api/account/delete", data={"password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"ok": True, "pending": True})
        for s in spies:
            s.assert_not_called()
        return email, tid

    def _signed_in(self, email):
        c = TestClient(self.appmod.app)
        c.post("/api/login", data={"email": email, "password": PW})
        return c.get("/api/me").status_code

    def test_the_owners_own_delete_is_recorded_and_finishes_by_itself(self):
        """Someone who asked to be erased must not have to come back and
        ask again because an add-on was down that minute."""
        email, tid = self._asked_during_the_outage()
        row = _admin_row("SELECT status, status_before_delete AS prev, "
                         "delete_after <= now() AS due FROM tenants "
                         "WHERE id=%s", (tid,))
        self.assertEqual((row["status"], row["prev"], row["due"]),
                         ("pending_delete", "active", True))
        self.assertIsNotNone(_admin_row(
            "SELECT 1 FROM admin_audit WHERE target=%s AND "
            "action='tenant_delete_scheduled'", (tid,)))
        # locked like any household waiting to be deleted
        self.assertNotEqual(self._signed_in(email), 200)
        # held while the add-on is down, done once it is back
        self.assertNotIn(tid, worker.purge_scheduled_deletions())
        self.assertIsNotNone(_admin_row("SELECT 1 FROM tenants WHERE id=%s",
                                        (tid,)))
        ext.set_gate(ext.Gate())
        self.assertIn(tid, worker.purge_scheduled_deletions())
        self.assertIsNone(_admin_row("SELECT 1 FROM tenants WHERE id=%s",
                                     (tid,)))

    def test_a_recorded_delete_can_be_called_off_like_any_other(self):
        email, tid = self._asked_during_the_outage()
        ext.set_gate(ext.Gate())
        r = self._console().post("/admin/console/tenant-restore",
                                 data={"tenant_id": tid})
        self.assertEqual(r.status_code, 200)
        row = _admin_row("SELECT status, delete_after FROM tenants "
                         "WHERE id=%s", (tid,))
        self.assertEqual((row["status"], row["delete_after"]),
                         ("active", None))
        self.assertEqual(self._signed_in(email), 200)

    def test_a_wrong_password_records_nothing(self):
        c, _, tid = self._household()
        self._closed()
        r = c.post("/api/account/delete", data={"password": "not-the-one-x"})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(_admin_row("SELECT status FROM tenants WHERE id=%s",
                                    (tid,))["status"], "active")

    def test_the_operators_immediate_delete_changes_nothing(self):
        _, email, tid = self._household()
        spies = self._spies()
        op = self._console()
        self._closed()
        r = op.post("/admin/console/tenant-delete", data={
            "tenant_id": tid, "confirm": email, "mode": "immediate"})
        self.assertEqual(r.status_code, 503)
        self.assertIn("Nothing was changed", r.text)
        for s in spies:
            s.assert_not_called()
        self.assertEqual(_admin_row("SELECT status FROM tenants WHERE id=%s",
                                    (tid,))["status"], "active")


class WhenTheRowsFailToGo(_Doors):

    def _wipe_fails(self, where, name):
        return mock.patch.object(where, name,
                                 side_effect=RuntimeError("database away"))

    def test_the_owners_own_delete(self):
        c, _, tid = self._household()
        iid = _bank(tid)
        with self._removed_at_plaid(iid), \
                self._wipe_fails(self.appmod, "_delete_tenant_rows"):
            r = c.post("/api/account/delete", data={"password": PW})
        self.assertEqual(r.status_code, 500, r.text)
        self.assertBankGone(tid, iid)

    def test_the_operators_immediate_delete(self):
        _, email, tid = self._household()
        iid = _bank(tid)
        op = self._console()
        with self._removed_at_plaid(iid), \
                self._wipe_fails(tenancy, "delete_tenant_rows"):
            r = op.post("/admin/console/tenant-delete", data={
                "tenant_id": tid, "confirm": email, "mode": "immediate"})
        self.assertEqual(r.status_code, 500)
        self.assertBankGone(tid, iid)

    def test_the_nightly_purge(self):
        _, _, tid = self._household()
        iid = _bank(tid)
        admin = tenancy.admin_connect()
        try:
            admin.execute("UPDATE tenants SET status='pending_delete', "
                          "delete_after=now() - interval '1 hour' "
                          "WHERE id=%s", (tid,))
            from oikonome.web.adminconsole import _audit
            with self._removed_at_plaid(iid), \
                    self._wipe_fails(tenancy, "delete_tenant_rows"), \
                    self.assertRaises(RuntimeError):
                worker._purge_one(admin, tid, ["pending_delete"], _audit)
        finally:
            admin.close()
        self.assertBankGone(tid, iid)


class AReclaimOvertakenByUse(_Doors):
    """The signup reclaim decides, lets go of the member lock and waits for
    the household's writers. A household that comes into use in that gap is
    left in place, with its banks."""

    def _reclaim(self, tid, email, roads):
        from oikonome.auth import signup_reclaim
        admin = tenancy.admin_connect()
        try:
            uid = admin.execute("UPDATE users SET verified_at=NULL WHERE "
                                "email=%s RETURNING id",
                                (email,)).fetchone()["id"]
            token = signup_reclaim.create(admin, uid, email, None, None)
        finally:
            admin.close()
        with mock.patch.object(self.appmod, "_reclaim_road",
                               side_effect=roads):
            return TestClient(self.appmod.app).post(
                "/signup/reclaim",
                data={"token": token, "password": "the-clickers-own-pw"},
                follow_redirects=False)

    def test_in_use_before_the_release_keeps_the_links(self):
        _, email, tid = self._household()
        iid = _bank(tid)
        with self._removed_at_plaid(iid) as release:
            r = self._reclaim(tid, email, ["replace", "blocked"])
        self.assertEqual(r.status_code, 409, r.text)
        release.assert_not_called()
        self.assertEqual(_bank_status(tid, iid)["access_token"], "tok")

    def test_in_use_during_the_release_shows_the_banks_as_gone(self):
        _, email, tid = self._household()
        iid = _bank(tid)
        with self._removed_at_plaid(iid):
            r = self._reclaim(tid, email, ["replace", "replace", "blocked"])
        self.assertEqual(r.status_code, 409, r.text)
        self.assertBankGone(tid, iid)


class AnMxReleaseThatFailed(unittest.TestCase):

    def test_its_marker_names_the_mx_user(self):
        conn = make_db()
        try:
            tid = conn.execute("SELECT current_setting('app.tenant_id') "
                               "AS t").fetchone()["t"]
            with budget.config_txn(conn) as cfg:
                cfg["mx_user_guid"] = "USR-invented-1"
        finally:
            conn.close()
        ids = erasure.collect_retry_ids(tid)
        self.assertEqual(ids["mx_user_guid"], "USR-invented-1")
        admin = tenancy.admin_connect()
        try:
            self.assertTrue(erasure.record_pending_release(
                admin, tid, {"mx_user": "error"}, ids))
        finally:
            admin.close()
        row = _admin_row("SELECT detail FROM admin_audit WHERE target=%s "
                         "AND action='external_release_pending'", (str(tid),))
        self.assertEqual(row["detail"]["retry"]["mx_user_guid"],
                         "USR-invented-1")


if __name__ == "__main__":
    unittest.main()
