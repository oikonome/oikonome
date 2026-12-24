"""An address confirmed while a gate add-on is not loaded.

The confirmation stands, since the person proved their mailbox, but the
add-on's hook runs only at the moment of confirmation. So the missed call is
recorded with the confirmation and made by the nightly job once the add-on
loads; otherwise confirming during
an outage would skip it for good.
"""

import unittest
import uuid

from oikonome import ext
from oikonome.auth import email_verify
from oikonome.db import tenancy

from .util import _ensure_db


class _Gate(ext.Gate):
    def __init__(self, fail_for=()):
        self.asked, self.fail_for = [], set(fail_for)

    def on_email_verified(self, admin, tenant_id, user_id):
        if user_id in self.fail_for:
            raise RuntimeError("the add-on's own failure")
        owed = admin.execute("SELECT verify_hook_owed_at AS o FROM users "
                             "WHERE id=%s", (user_id,)).fetchone()["o"]
        self.asked.append((str(tenant_id), user_id, owed is not None))


class ConfirmedWithoutTheAddOn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.addCleanup(ext.set_gate, None)
        self.admin = tenancy.admin_connect()
        self.addCleanup(self.admin.close)
        self.admin.execute("UPDATE users SET verify_hook_owed_at=NULL "
                           "WHERE verify_hook_owed_at IS NOT NULL")

    def _person(self):
        tid = self.admin.execute("INSERT INTO tenants (name) VALUES ('t') "
                                 "RETURNING id").fetchone()["id"]
        uid = self.admin.execute(
            "INSERT INTO users (tenant_id, email, password_hash) "
            "VALUES (%s, %s, 'x') RETURNING id",
            (tid, f"vh-{uuid.uuid4().hex[:10]}@example.dev")).fetchone()["id"]
        return str(tid), uid

    def _confirm(self, uid):
        token = email_verify.create(self.admin, uid)
        row = email_verify.lookup(self.admin, token)
        self.assertTrue(email_verify.consume(self.admin, row["id"], uid))

    def _row(self, uid):
        return self.admin.execute(
            "SELECT verified_at, verify_hook_owed_at AS owed FROM users "
            "WHERE id=%s", (uid,)).fetchone()

    def test_the_question_waits_for_the_add_on_and_is_asked_once(self):
        tid, uid = self._person()
        ext.set_gate(ext._FailClosedGate())
        self._confirm(uid)
        row = self._row(uid)
        self.assertIsNotNone(row["verified_at"])
        self.assertIsNotNone(row["owed"])
        gate = _Gate()
        ext.set_gate(gate)
        self.assertEqual(email_verify.replay_owed(), 1)
        # the hook can see it is being asked late
        self.assertEqual(gate.asked, [(tid, uid, True)])
        self.assertIsNone(self._row(uid)["owed"])
        self.assertEqual(email_verify.replay_owed(), 0)

    def test_a_confirmation_with_the_add_on_loaded_owes_nothing(self):
        tid, uid = self._person()
        gate = _Gate()
        ext.set_gate(gate)
        self._confirm(uid)
        self.assertEqual(gate.asked, [(tid, uid, False)])
        self.assertIsNone(self._row(uid)["owed"])

    def test_one_that_fails_is_kept_and_the_rest_are_asked(self):
        (_, bad), (tid, good) = self._person(), self._person()
        ext.set_gate(ext._FailClosedGate())
        self._confirm(bad)
        self._confirm(good)
        gate = _Gate(fail_for=[bad])
        ext.set_gate(gate)
        with self.assertLogs("oikonome.auth", "ERROR"):
            self.assertEqual(email_verify.replay_owed(), 1)
        self.assertEqual(gate.asked, [(tid, good, True)])
        self.assertIsNotNone(self._row(bad)["owed"])

    def test_the_app_role_cannot_clear_the_mark(self):
        import psycopg
        _, uid = self._person()
        conn = tenancy.control_connect()
        try:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE users SET verify_hook_owed_at=NULL "
                             "WHERE id=%s", (uid,))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
