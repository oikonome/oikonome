"""A bill's pause and its occurrence cap follow a rename or purge that
lands at the same moment.

Both settings are stored by the bill's NAME in the household settings
document, and a rename moves them (a purge drops them) under the bill's
own transaction, so no reader sees the bill and its settings disagree.
That only holds if the two writers of those settings decide against the
committed bill:

  * Pause checks that the bill exists. Checked before the settings row
    lock, a rename committing in between leaves the pause under the old
    name: the renamed bill is counted again, and the leftover name pauses
    any bill later added under it. Checked under the lock, the request
    sees the rename and is refused.
  * Save writes the cap. Written after the bill's transaction commits, a
    rename from another device in between leaves the cap behind on the
    old name. Written inside it, the cap commits with the bill row and
    the rename carries it.
"""

import threading
import time
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, budget

from .lock_order_util import THIS_SUITES_BACKENDS, backend_pid
from .util import _ensure_db, seed_accounts, write_config


def _client():
    import os
    os.environ["OIKONOME_DEV"] = "1"
    _ensure_db()
    import oikonome.web.app as appmod
    appmod.DEV_MODE = True
    return TestClient(appmod.app)


def _another_backend_waits(own_pid: int, timeout: float = 10.0) -> bool:
    admin = tenancy.admin_connect()
    try:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if admin.execute(
                    "SELECT 1 FROM pg_locks WHERE NOT granted AND pid <> %s"
                    f" AND pid IN {THIS_SUITES_BACKENDS}",
                    (own_pid,)).fetchone():
                return True
            time.sleep(0.02)
        return False
    finally:
        admin.close()


RENAMED_OR_DELETED = "this bill was renamed or deleted — reload"


class APauseOrCapRacingARename(unittest.TestCase):

    def setUp(self):
        self.client = _client()
        self.client.post("/api/signup", data={
            "email": f"pause-race-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        self.tid = self.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(self.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()
        r = self.client.post("/api/bills/save", json={
            "payee": "Quillmere Gym", "amount": 30, "cadence": "MONTHLY:1"})
        self.assertEqual(r.status_code, 200, r.text)

    def _cfg(self) -> dict:
        conn = tenancy.tenant_connect(self.tid)
        try:
            return budget.load_config(conn)
        finally:
            conn.close()

    def _pause_while(self, change, disabled=True):
        """Press Pause (or Resume) while another device holds the settings row in the
        middle of `change(conn)`; the change commits while Pause waits."""
        other = tenancy.tenant_connect(self.tid)
        answer = {}
        try:
            # a bill write's own locks in their order (the claim lock, the
            # ceiling lock), then the settings row it takes last
            with bills.bill_write(other):
                bills.lock_active_bills(other)
                other.execute("SELECT config FROM tenant_settings FOR UPDATE")
                t = threading.Thread(target=lambda: answer.update(
                    r=self.client.post("/api/bills/toggle", json={
                        "payee": "Quillmere Gym", "disabled": disabled})))
                t.start()
                self.assertTrue(_another_backend_waits(backend_pid(other)),
                                "Pause never reached the settings row")
                change(other)
            t.join(30)
            self.assertFalse(t.is_alive())
        finally:
            other.close()
        return answer["r"]

    def test_a_pause_racing_a_rename_does_not_strand_under_the_old_name(self):
        r = self._pause_while(
            lambda c: bills.rename_bill(c, "Quillmere Gym", "Quillmere Club"))
        self.assertEqual(r.status_code, 404, r.text)
        # the words say what happened and what to do, not "no such bill"
        self.assertEqual(r.json()["detail"], RENAMED_OR_DELETED)
        self.assertNotIn("Quillmere Gym", self._cfg().get("disabled_bills")
                         or [])

    def test_a_pause_racing_a_purge_does_not_come_back_with_the_name(self):
        r = self._pause_while(lambda c: bills.delete_bill(c, "Quillmere Gym"))
        self.assertEqual(r.status_code, 404, r.text)
        self.assertNotIn("Quillmere Gym", self._cfg().get("disabled_bills")
                         or [])

    def test_a_resume_racing_a_rename_is_refused_not_reported_done(self):
        # the bill is paused; another device renames it (the pause moves
        # with it) while a stale form resumes it by the old name
        r = self.client.post("/api/bills/toggle", json={
            "payee": "Quillmere Gym", "disabled": True})
        self.assertEqual(r.json()["disabled"], True, r.text)
        r = self._pause_while(
            lambda c: bills.rename_bill(c, "Quillmere Gym", "Quillmere Club"),
            disabled=False)
        self.assertEqual(r.status_code, 404, r.text)
        self.assertEqual(r.json()["detail"], RENAMED_OR_DELETED)
        self.assertEqual(self._cfg().get("disabled_bills"), ["Quillmere Club"])

    def test_a_resume_of_a_bill_never_paused_answers_its_stored_state(self):
        r = self.client.post("/api/bills/toggle", json={
            "payee": "Quillmere Gym", "disabled": False})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["disabled"], False)

    def test_a_cap_saved_as_a_rename_lands_follows_the_bill(self):
        # another device renames the bill the moment this save's own bill
        # work is done; the cap must still land on the renamed bill
        real = bills.apply_txn_categories
        fired = []

        def rename_elsewhere(conn, **kw):
            if not fired:
                fired.append(True)
                other = tenancy.tenant_connect(self.tid)
                try:
                    bills.rename_bill(other, "Quillmere Gym", "Quillmere Club")
                finally:
                    other.close()
            return real(conn, **kw)

        with mock.patch.object(bills, "apply_txn_categories",
                               rename_elsewhere):
            self.client.post("/api/bills/save", json={
                "payee": "Quillmere Gym", "orig_payee": "Quillmere Gym",
                "amount": 30, "cadence": "MONTHLY:1", "cap": 3})
        self.assertTrue(fired)
        self.assertEqual(self._cfg().get("occurrence_caps"),
                         {"Quillmere Club": 3})


if __name__ == "__main__":
    unittest.main()
