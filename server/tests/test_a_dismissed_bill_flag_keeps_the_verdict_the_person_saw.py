"""Dismissing a bill's health pill or fit hint keeps the verdict the
person saw, not the one the server reads at the moment of the press.

The list a person reads can be minutes old. If the bill's finding moved in
between — a new charge turned "missed one cycle" into "amount changed", or
the fit's amount moved — re-reading it at the press would store a
dismissal of a problem nobody was shown, and that new problem would stay
hidden. The client sends what its pill showed (`shown`); the door keeps
that, so a problem that has since changed comes straight back. A client
that sends nothing (a phone already in the stores) is answered as before:
the finding read at the press is kept.

Every name and figure here is invented.
"""
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, budget

from .util import _ensure_db, seed_accounts, write_config

PAYEE = "Lantern Water Co"
NOW = {"health": "mismatch",
       "suggestion": {"action": "review", "reason": "anchor_off"},
       "fit": {"kind": "occurrence", "cadence": "MONTHLY:1",
               "by_month_day": None, "amount": 35.0}}


class ADismissKeepsWhatWasShown(unittest.TestCase):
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
            "email": f"hintshown-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()
        r = cls.client.post("/api/bills/save", json={
            "payee": PAYEE, "amount": 20, "cadence": "MONTHLY:1"})
        assert r.status_code == 200, r.text

    def setUp(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(conn) as cfg:
                cfg.pop("dismissed_hints", None)
                cfg.pop("dismissed_health", None)
            conn.commit()
        finally:
            conn.close()
        p = mock.patch.object(bills, "analyze_bills",
                              lambda conn, today=None, *, payee=None:
                              {payee: NOW})
        p.start()
        self.addCleanup(p.stop)

    def _stored(self, key):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return (budget.load_config(conn).get(key) or {}).get(PAYEE)
        finally:
            conn.close()

    def _post(self, **body):
        return self.client.post("/api/bills/hint",
                                json={"payee": PAYEE, **body})

    def test_a_health_dismissal_keeps_the_problem_that_was_shown(self):
        r = self._post(target="health",
                       shown={"health": "stale", "action": "review"})
        self.assertEqual(r.status_code, 200, r.text)
        got = self._stored("dismissed_health")
        self.assertEqual(("stale", "review"), (got["health"], got["action"]))
        # the problem has moved on since, so the list (which hides a pill
        # only while its health is the one kept) shows the new one
        self.assertNotEqual(NOW["health"], got["health"])

    def test_a_fit_dismissal_keeps_the_fit_that_was_shown(self):
        shown = {"kind": "occurrence", "cadence": "MONTHLY:1",
                 "by_month_day": None, "amount": 20.0}
        r = self._post(target="fit", shown=shown)
        self.assertEqual(r.status_code, 200, r.text)
        got = self._stored("dismissed_hints")
        self.assertEqual(20.0, got["amount"])
        self.assertFalse(bills.fit_matches_dismissal(NOW["fit"], got))

    def test_a_twice_monthly_fit_keeps_its_days(self):
        shown = {"kind": "occurrence", "cadence": "MONTHLY:1",
                 "by_month_day": [3, 18], "amount": 35.0}
        self.assertEqual(200, self._post(target="fit",
                                         shown=shown).status_code)
        self.assertEqual([3, 18],
                         self._stored("dismissed_hints")["by_month_day"])

    def test_a_fit_on_the_last_day_of_the_month_can_be_dismissed(self):
        # -1 is the last day, as ledger_fit names it
        for days in ([15, -1], [-1]):
            with self.subTest(days=days):
                fit = {"kind": "occurrence", "cadence": "MONTHLY:1",
                       "by_month_day": days, "amount": 35.0}
                r = self._post(target="fit", shown=fit)
                self.assertEqual(200, r.status_code, r.text)
                self.assertTrue(bills.fit_matches_dismissal(
                    fit, self._stored("dismissed_hints")))

    def test_a_shown_health_that_is_no_dismissable_problem_keeps_nothing(self):
        r = self._post(target="health", shown={"health": "ok"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self._stored("dismissed_health"))

    def test_a_client_that_sends_nothing_keeps_the_finding_read_now(self):
        self.assertEqual(200, self._post(target="health").status_code)
        got = self._stored("dismissed_health")
        self.assertEqual(("mismatch", "review"),
                         (got["health"], got["action"]))
        self.assertEqual(200, self._post(target="fit").status_code)
        self.assertEqual(35.0, self._stored("dismissed_hints")["amount"])

    def test_a_malformed_shown_verdict_is_refused(self):
        for target, shown in (("health", {"health": 7}),
                              ("health", {"health": "stale", "action": [1]}),
                              ("health", "stale"),
                              ("fit", {"kind": "occurrence",
                                       "amount": "lots"}),
                              ("fit", {"kind": "occurrence", "amount": 5,
                                       "by_month_day": [40]}),
                              ("fit", {"kind": "occurrence", "amount": 5,
                                       "by_month_day": [0]})):
            with self.subTest(target=target, shown=shown):
                r = self._post(target=target, shown=shown)
                self.assertEqual(400, r.status_code, r.text)


if __name__ == "__main__":
    unittest.main()
