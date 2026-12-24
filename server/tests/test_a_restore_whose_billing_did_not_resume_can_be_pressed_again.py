"""Restoring a household lifts the pause its scheduled deletion put on its
subscription, and that half can fail on its own: the payment provider does
not answer, or the billing add-on is not loaded.

The household is active by then, so the retry the console asks for is a
Restore of a household that is no longer frozen. It must reach the gate
again, and the tenant page must offer it until the pause is known lifted;
otherwise the household keeps full access while nothing is charged.
"""

import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome import ext
from oikonome.db import tenancy

from .util import _ensure_db

RETRY = "restore again (billing still paused)"


class _Gate(ext.Gate):
    """Answers the resume with each word in turn."""

    def __init__(self, *words):
        self.words, self.asked = list(words), []

    def on_tenant_restored(self, tenant_id):
        self.asked.append(str(tenant_id))
        return self.words.pop(0)


class RestoreRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        cls.appmod = appmod

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        env = mock.patch.dict(os.environ,
                              {"OIKONOME_ADMIN_TOKEN": "op-token-" + "x" * 24})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(ext.set_gate, None)
        self.op = TestClient(self.appmod.app)
        self.op.post("/admin/console/login",
                     data={"token": os.environ["OIKONOME_ADMIN_TOKEN"]},
                     follow_redirects=False)
        admin = tenancy.admin_connect()
        try:
            self.tid = str(admin.execute(
                "INSERT INTO tenants (name, status, delete_after) VALUES "
                "(%s, 'pending_delete', now() + interval '3 days') "
                "RETURNING id",
                (f"r-{uuid.uuid4().hex[:8]}",)).fetchone()["id"])
        finally:
            admin.close()

    def _restore(self, tid=None):
        r = self.op.post("/admin/console/tenant-restore",
                         data={"tenant_id": tid or self.tid})
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.text

    def _page(self):
        return self.op.get(f"/admin/console/tenant/{self.tid}").text

    def test_a_second_press_resumes_what_the_first_could_not(self):
        gate = _Gate("resume_failed", "resumed")
        ext.set_gate(gate)
        self.assertIn("still paused", self._restore())
        self.assertIn(RETRY, self._page())
        self.assertIn("collecting again now", self._restore())
        self.assertEqual(gate.asked, [self.tid, self.tid])
        self.assertNotIn(RETRY, self._page())

    def test_the_offer_goes_when_nothing_is_paused_any_more(self):
        ext.set_gate(_Gate("resume_failed", "not_paused"))
        self._restore()
        self.assertIn("nothing to restore", self._restore())
        self.assertNotIn(RETRY, self._page())

    def test_a_restore_without_the_add_on_is_recorded_unfinished(self):
        ext.set_gate(ext._FailClosedGate())
        self.assertIn("add-on is not loaded", self._restore())
        self.assertIn(RETRY, self._page())

    def test_a_household_that_does_not_exist_asks_the_gate_nothing(self):
        gate = _Gate()
        ext.set_gate(gate)
        self.assertIn("No such tenant", self._restore(str(uuid.uuid4())))
        self.assertEqual(gate.asked, [])


if __name__ == "__main__":
    unittest.main()
