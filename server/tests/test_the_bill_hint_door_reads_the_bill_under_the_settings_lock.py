"""The bill hint door reads the bill it names under the settings row.

A dismissal is kept in the settings document under the bill's stored
name, and a rename from another device moves it to the new name under
that same row lock. So the door resolves the name once it holds the lock,
as the pause door does: a rename that lands just before is followed — the
dismissal is stored (or removed) under the name the bill now holds — and a
name no bill answers to is refused, never answered "ok" with nothing done.
"""
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, budget
from oikonome.web import api_bills

from .util import _ensure_db, seed_accounts, write_config

CLEAN, STORED = "Harbor Gym", "Harbor Gym  "
FINDING = {"health": "stale", "suggestion": None,
           "fit": {"kind": "cadence", "cadence": "WEEKLY:1",
                   "by_month_day": None, "amount": 20.0}}


class HintDoorReadsTheBillUnderTheLock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from oikonome.web import security
        security._limiter._hits.clear()
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        r = cls.client.post("/api/signup", data={
            "email": f"hintlock-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()

    def _sql(self, q, args=()):
        conn = tenancy.tenant_connect(self.tid)
        try:
            conn.execute(q, args)
            conn.commit()
        finally:
            conn.close()

    def _cfg(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return budget.load_config(conn)
        finally:
            conn.close()

    def _set_cfg(self, mutate):
        conn = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(conn) as cfg:
                mutate(cfg)
            conn.commit()
        finally:
            conn.close()

    def setUp(self):
        self._sql("DELETE FROM bills WHERE id=%s", (bills._slug(CLEAN),))
        self._set_cfg(lambda c: (c.pop("dismissed_hints", None),
                                 c.pop("dismissed_health", None)))
        r = self.client.post("/api/bills/save", json={
            "payee": CLEAN, "amount": 20, "cadence": "MONTHLY:1"})
        self.assertEqual(r.status_code, 200, r.text)
        self._sql("UPDATE bills SET payee=%s WHERE payee=%s", (STORED, CLEAN))

    def _renamed_before_the_lock(self, key=None):
        """The door's settings write, with another device's rename of the
        bill (and of what the settings keep under its name) committed just
        before it takes the lock."""
        real = api_bills._save_payee_config

        def _late(conn, mutate):
            conn.commit()
            self._sql("UPDATE bills SET payee=%s WHERE payee=%s",
                      (CLEAN, STORED))
            if key:
                def _move(cfg):
                    held = cfg.get(key) or {}
                    if STORED in held:
                        held[CLEAN] = held.pop(STORED)
                        cfg[key] = held
                self._set_cfg(_move)
            return real(conn, mutate)
        return mock.patch.object(api_bills, "_save_payee_config", _late)

    @staticmethod
    def _analysis(conn, today=None, *, payee=None):
        row = conn.execute("SELECT 1 FROM bills WHERE payee=%s",
                           (payee,)).fetchone()
        return {payee: FINDING} if row else {}

    def test_a_dismiss_follows_a_rename_that_landed_before_its_lock(self):
        for target, key in (("fit", "dismissed_hints"),
                            ("health", "dismissed_health")):
            with self.subTest(target):
                self.setUp()
                with mock.patch.object(bills, "analyze_bills",
                                       self._analysis), \
                        self._renamed_before_the_lock():
                    r = self.client.post("/api/bills/hint", json={
                        "payee": STORED, "target": target})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["payee"], CLEAN)
                self.assertEqual(list(self._cfg().get(key) or {}), [CLEAN])

    def test_a_restore_follows_a_rename_that_landed_before_its_lock(self):
        self._set_cfg(lambda c: c.__setitem__(
            "dismissed_hints", {STORED: dict(FINDING["fit"])}))
        with self._renamed_before_the_lock("dismissed_hints"):
            r = self.client.post("/api/bills/hint", json={
                "payee": STORED, "action": "restore"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["payee"], CLEAN)
        self.assertEqual(self._cfg().get("dismissed_hints") or {}, {})

    def test_a_name_no_bill_answers_to_is_refused(self):
        for action in ("dismiss", "restore"):
            with self.subTest(action):
                r = self.client.post("/api/bills/hint", json={
                    "payee": "No Such Bill Co", "action": action})
                self.assertEqual(r.status_code, 404, r.text)

    def test_a_dismissal_left_under_a_name_with_no_bill_can_be_restored(self):
        self._set_cfg(lambda c: c.__setitem__(
            "dismissed_hints", {"Gone Bill Co": dict(FINDING["fit"])}))
        r = self.client.post("/api/bills/hint", json={
            "payee": "Gone Bill Co", "action": "restore"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._cfg().get("dismissed_hints") or {}, {})


if __name__ == "__main__":
    unittest.main()
