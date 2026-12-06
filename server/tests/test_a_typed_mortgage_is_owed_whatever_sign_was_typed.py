"""A typed-in mortgage is a debt whatever sign was typed.

What breaks if these fail: a balance is naturally typed positive, so a
mortgage of 250,000 typed as "250000" added to net worth while the debt
plan read it as owed — one row an asset on one page and a liability on
the other, net worth too high by twice the loan (specs/counted-figures.md,
"A typed-in mortgage is owed whatever sign was typed")."""

import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.engine import debt, reporting
from oikonome.sync import restore

from .util import TODAY, _ensure_db, make_db, write_config

HOME = {"name": "Home", "kind": "property", "value": 380000.0,
        "as_of": "2025-09-02", "acquired_on": "2025-09-02"}
LOAN = {"name": "Brindlemoor Loan", "kind": "mortgage", "value": -215000.0,
        "as_of": "2026-05-04", "acquired_on": "2026-01-06"}
MONTHS = ["2025-08", "2025-12", "2026-01", "2026-04", TODAY.isoformat()[:7]]


class PositiveMortgageReadsAsOwed(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.conn.execute("UPDATE accounts SET balance_current = 0"
                          " WHERE id = 'card'")

    def tearDown(self):
        self.conn.close()

    def _read(self, loan):
        write_config(self.conn, manual_assets=[HOME, loan])
        with mock.patch.object(reporting, "_reconstruct_trend",
                               return_value=[[m, 5000.0] for m in MONTHS]):
            nw = reporting.compute_networth(self.conn, today=TODAY)
        plan = [(d["id"], d["balance"])
                for d in debt.build(self.conn, TODAY)["debts"]]
        return (nw["property_net"], nw["full_total"], nw["mortgage_payoff"],
                nw["full_trend"], [p["value"] for p in nw["property_items"]],
                plan)

    def test_a_positive_mortgage_reads_as_its_negative_twin(self):
        neg = self._read(LOAN)
        pos = self._read(dict(LOAN, value=215000.0))
        self.assertEqual(pos, neg)
        self.assertEqual(neg[0], 380000.0 - 215000.0)
        self.assertEqual(neg[2], 215000.0)
        self.assertEqual(neg[5], [("manual:brindlemoor loan", 215000.0)])

    def test_the_restore_stores_a_mortgage_as_owed(self):
        cfg = {"manual_assets": [dict(LOAN, value=215000.0), HOME]}
        restore.clean_manual_assets(cfg)
        self.assertEqual([a["value"] for a in cfg["manual_assets"]],
                         [-215000.0, 380000.0])


class SettingsDoorStoresAMortgageAsOwed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        cls.client.post("/api/signup", data={
            "email": f"posm-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})

    def test_a_positive_mortgage_is_saved_negative(self):
        r = self.client.post("/api/settings", json={"manual_assets": [
            {"name": "Brindlemoor Loan", "kind": "mortgage", "value": 215000},
            {"name": "Home", "kind": "property", "value": 380000}]})
        self.assertEqual(r.status_code, 200, r.text)
        got = self.client.get("/api/settings").json()["manual_assets"]
        self.assertEqual([a["value"] for a in got], [-215000.0, 380000.0])


if __name__ == "__main__":
    unittest.main()
