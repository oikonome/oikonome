"""Two typed-in loans that share a name: refused where they are made,
read safely where they already exist.

What breaks if these fail: the plan kept only the first of two loans of
one name (the second's balance missing from every figure), or gave the
second a positional id so that deleting a row, reordering the list or a
linked mortgage arriving moved one loan's saved rate onto the other, or
gave both the one ledger payment that pays one of them and quoted payoff
dates too early (specs/debt-plan.md, "A hand-entered loan joins the
plan")."""

import datetime as dt
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.engine import debt, reporting
from oikonome.sync import restore

from .util import TODAY, _ensure_db, add_txn, make_db, write_config

FIRST = {"name": "Quillon Loans", "kind": "other", "value": -12000.0,
         "as_of": "2026-05-04"}
SECOND = {"name": "quillon  loans", "kind": "other", "value": -8000.0,
          "as_of": "2026-05-04"}
WORDS = ('Two loans are both named "Quillon Loans" — give one a different '
         'name so the debt plan can tell them apart.')


class StoredSharedNames(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.conn.execute("UPDATE accounts SET balance_current = 0"
                          " WHERE id = 'card'")

    def tearDown(self):
        self.conn.close()

    def _plan(self, assets, overrides=None):
        write_config(self.conn, manual_assets=assets, debt_plan={
            "method": "avalanche", "extra_monthly": 0,
            "debts": overrides or {}})
        return debt.build(self.conn, TODAY)

    def test_both_join_the_plan_and_add_up_to_net_worth(self):
        r = self._plan([FIRST, SECOND])
        self.assertEqual(sorted((d["id"], d["balance"]) for d in r["debts"]),
                         [("manual:quillon loans#1", 12000.0),
                          ("manual:quillon loans#2", 8000.0)])
        with mock.patch.object(reporting, "_reconstruct_trend",
                               return_value=[]):
            nw = reporting.compute_networth(self.conn, today=TODAY)
        self.assertEqual(r["plan"]["starting"], -nw["property_net"])
        self.assertTrue(r["loan_name_note"].startswith(WORDS))
        self.assertEqual(nw["loan_name_note"], r["loan_name_note"])

    def test_no_stored_override_applies_to_either(self):
        ov = {"manual:quillon loans": {"apr": 4.4},
              "manual:quillon loans#1": {"apr": 5.5},
              "manual:quillon loans#2": {"apr": 6.9, "min_payment": 180}}
        r = self._plan([FIRST, SECOND], ov)
        self.assertEqual({d["apr_source"] for d in r["debts"]}, {"typical"})
        self.assertNotIn("you", {d["min_source"] for d in r["debts"]})

    def test_deleting_or_reordering_never_moves_an_override(self):
        ov = {"manual:quillon loans#2": {"apr": 6.9, "min_payment": 180}}
        for assets in ([SECOND, FIRST], [SECOND]):
            with self.subTest(n=len(assets)):
                r = self._plan(assets, ov)
                self.assertNotIn(6.9, [d["apr"] for d in r["debts"]])

    def test_a_linked_mortgage_arriving_never_renumbers_a_marked_row(self):
        home = {"name": "Mortgage", "kind": "mortgage", "value": -205000.0}
        rent = dict(home, value=-87000.0, separate_loan=True)
        before = [d["id"] for d in self._plan([home, rent])["debts"]]
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('mort','it1','Home Loan','loan',"
            "'mortgage',201000)")
        after = self._plan([home, rent], {"manual:mortgage": {"apr": 3.1}})
        self.assertEqual(before, ["manual:mortgage#1", "manual:mortgage#2"])
        got = {d["id"]: d["apr_source"] for d in after["debts"]}
        self.assertIn("manual:mortgage#2", got)
        self.assertNotIn("manual:mortgage", got)
        self.assertNotEqual(got["manual:mortgage#2"], "you")

    def test_a_row_named_like_a_display_id_keeps_its_own(self):
        car = {"name": "Car", "kind": "other", "value": -9000.0}
        odd = {"name": "Car#2", "kind": "other", "value": -3000.0}
        r = self._plan([car, dict(car, value=-6000.0), odd],
                       {"manual:car#2": {"apr": 2.2}})
        ids = [d["id"] for d in r["debts"]]
        self.assertEqual(len(ids), len(set(ids)), ids)
        mine = {d["balance"]: (d["id"], d["apr"]) for d in r["debts"]}
        self.assertEqual(mine[3000.0], ("manual:car#2", 2.2))
        self.assertNotEqual(mine[9000.0][1], 2.2)
        self.assertNotEqual(mine[6000.0][1], 2.2)

    def test_one_ledger_payment_is_not_the_minimum_of_both(self):
        for back in (5, 35, 65):
            add_txn(self.conn, TODAY - dt.timedelta(days=back), 250.0,
                    "QUILLON LOANS ACH", primary="LOAN_PAYMENTS",
                    account="chk")
        r = self._plan([FIRST, SECOND])
        self.assertEqual({d["min_basis"] for d in r["debts"]}, {"estimate"})
        # a uniquely named loan still reads the ledger's payment
        r = self._plan([FIRST])
        self.assertEqual([d["min_basis"] for d in r["debts"]], ["ledger"])

    def test_the_restore_keeps_both_and_says_so(self):
        cfg = {"manual_assets": [FIRST, SECOND]}
        notes = restore.clean_manual_assets(cfg)
        self.assertEqual(len(cfg["manual_assets"]), 2)
        self.assertIn(WORDS, notes)


class TheDoorsRefuseSharedNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        cls.client.post("/api/signup", data={
            "email": f"dupl-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})

    def test_the_settings_save_refuses_two_loans_of_one_name(self):
        r = self.client.post("/api/settings", json={"manual_assets": [
            {"name": "Quillon Loans", "kind": "other", "value": -12000},
            {"name": "quillon  loans", "kind": "mortgage", "value": 8000}]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"], WORDS)
        # rows the plan does not read may share a name
        r = self.client.post("/api/settings", json={"manual_assets": [
            {"name": "Car", "kind": "vehicle", "value": 9000},
            {"name": "car", "kind": "vehicle", "value": 4000}]})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_override_door_keeps_nothing_under_a_display_id(self):
        from oikonome.db import tenancy
        tid = self.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            # stored before the settings door refused it
            write_config(conn, manual_assets=[FIRST, SECOND])
        finally:
            conn.close()
        # every client sends a row per listed debt: an empty one is dropped
        r = self.client.post("/api/debt-plan", json={"debts": {
            "manual:quillon loans#1": {"apr": None, "min_payment": None,
                                       "skip": False}}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("manual:quillon loans#1", r.json()["overrides"])
        r = self.client.post("/api/debt-plan", json={"debts": {
            "manual:quillon loans#2": {"apr": 5}}})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"], WORDS)

    def _resolve_by_renaming(self, which):
        """Two loans of one name, a bare override stored under it from
        before (typed when one of them stood alone), then the person
        renames one of them on the Net Worth page."""
        from oikonome.db import tenancy
        from oikonome.engine import budget
        tid = self.client.get("/api/me").json()["tenant_id"]
        twin = dict(FIRST, name="QUILLON LOANS", value=-8000.0)
        conn = tenancy.tenant_connect(tid)
        try:
            write_config(conn, manual_assets=[FIRST, twin], debt_plan={
                "method": "avalanche", "extra_monthly": 0,
                "debts": {"manual:quillon loans": {"apr": 4.4}}})
        finally:
            conn.close()
        sent = [dict(FIRST), dict(twin)]
        sent[which]["name"] = "Quillon Auto"
        r = self.client.post("/api/settings", json={"manual_assets": sent})
        self.assertEqual(r.status_code, 200, r.text)
        conn = tenancy.tenant_connect(tid)
        try:
            cfg = budget.load_config(conn)
            plan = debt.build(conn, TODAY)
        finally:
            conn.close()
        return r.json(), cfg, plan

    def test_renaming_either_loan_never_hands_the_other_the_shared_rate(self):
        for which in (0, 1):
            with self.subTest(renamed=which):
                reply, cfg, plan = self._resolve_by_renaming(which)
                self.assertNotIn("manual:quillon loans",
                                 cfg["debt_plan"].get("debts") or {})
                kept = next(d for d in plan["debts"]
                            if d["id"] == "manual:quillon loans")
                self.assertEqual(kept["apr_source"], "typical")
                self.assertEqual(reply.get("loan_override_notes"), [
                    'What you saved for "Quillon Loans" was cleared because '
                    "two loans shared that name — it could have been "
                    "either loan's. Type it again on the debt plan."])


if __name__ == "__main__":
    unittest.main()
