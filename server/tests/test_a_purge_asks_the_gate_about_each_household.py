"""The nightly purge erases a household only when the installed gate says
its deletion is due.

A gate may owe a household something before it goes (a warning that reached
its owner). Its own sweep runs before the purge in the same night, but a
sweep that failed or never ran must not end in an erasure, so the purge
asks for each household itself. No answer is a no."""

import unittest
import uuid
from unittest import mock

from oikonome import ext
from oikonome.db import tenancy
from oikonome.jobs import worker

from .util import _ensure_db


class PurgeAsksTheGateTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect()
        self.addCleanup(self.admin.close)

    def _due(self):
        tid = str(tenancy.create_tenant(self.admin,
                                        f"due-{uuid.uuid4().hex[:8]}"))
        self.admin.execute(
            "UPDATE tenants SET status = 'pending_delete', "
            "delete_after = now() - interval '1 hour' WHERE id = %s", (tid,))
        self.addCleanup(self.admin.execute,
                        "UPDATE tenants SET status = 'active', "
                        "delete_after = NULL WHERE id = %s", (tid,))
        return tid

    def _row(self, tid):
        return self.admin.execute(
            "SELECT status, purge_claimed_at FROM tenants WHERE id = %s",
            (tid,)).fetchone()

    def test_a_household_the_gate_holds_is_kept_and_the_rest_go(self):
        held, unanswered, due = (self._due() for _ in range(3))

        def purge_due(_admin, tid):
            if str(tid) == unanswered:
                raise RuntimeError("the gate cannot say")
            return str(tid) != held
        with mock.patch.object(ext.gate, "purge_due", purge_due,
                               create=True):
            done = worker.purge_scheduled_deletions()
        self.assertIn(due, done)
        self.assertIsNone(self._row(due))
        for tid in (held, unanswered):
            row = self._row(tid)
            self.assertEqual(row["status"], "pending_delete")
            self.assertIsNone(row["purge_claimed_at"])
        # nothing told the operator a held household failed; one the gate
        # could not answer for is on record
        failed = {r["target"] for r in self.admin.execute(
            "SELECT target FROM admin_audit "
            "WHERE action = 'tenant_purge_failed' AND target = ANY(%s)",
            ([held, unanswered],)).fetchall()}
        self.assertEqual(failed, {unanswered})

    def test_without_an_add_on_every_deletion_is_due(self):
        self.assertTrue(ext.Gate().purge_due(self.admin, uuid.uuid4()))

    def test_an_add_on_that_did_not_load_says_nothing_is_due(self):
        with self.assertRaises(ext.GateUnavailable):
            ext._FailClosedGate().purge_due(self.admin, uuid.uuid4())


if __name__ == "__main__":
    unittest.main()
