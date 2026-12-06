"""The one-number budget through the API (specs/one-number-budget.md):
the style switch, a form opened before it, a view-only member, a restore,
and what a client that predates the setting reads.

The invented household takes home $4,000 a month and plans to save $500.
"""

import datetime as dt
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget
from oikonome.sync import export, restore

from . import body_fuzz
from .util import add_ledger_history, add_txn, seed_accounts

CATEGORY_PLAN = {"food_monthly": 600.0, "other_monthly": 900.0,
                 "dynamic_variable_budget": False,
                 "custom_buckets": [{"name": "Pets", "monthly": 80.0,
                                     "parent": "other", "categories": [],
                                     "merchants": ["pine pet supply"]}]}
CATEGORY_KEYS = tuple(CATEGORY_PLAN)


def stored(tid):
    conn = tenancy.tenant_connect(tid)
    try:
        return budget.load_config(conn)
    finally:
        conn.close()


class Doors(unittest.TestCase):
    def setUp(self):
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        self.app = appmod.app
        self.client, _email, self.tid = body_fuzz.signup(self.app, "one")
        self.addCleanup(self.client.close)
        conn = tenancy.tenant_connect(self.tid)
        try:
            seed_accounts(conn)
            self.today = dt.date.today()
            add_ledger_history(conn, self.today)
        finally:
            conn.close()

    def save(self, **body):
        return self.client.post("/api/settings", json=body)

    def household(self, *, income=4000.0, one=True):
        body = dict(CATEGORY_PLAN, savings_goals=[
            {"name": "Savings", "monthly_plan": 500}])
        if income:
            body["budgeted_income_monthly"] = income
        r = self.save(**body)
        self.assertEqual(r.status_code, 200, r.text[:300])
        if one:
            r = self.save(budget_mode="one_number")
            self.assertEqual(r.status_code, 200, r.text[:300])

    def spend(self, amount, payee, **kw):
        conn = tenancy.tenant_connect(self.tid)
        try:
            add_txn(conn, self.today, amount, payee, **kw)
        finally:
            conn.close()

    def today_full(self):
        r = self.client.get("/api/today/full")
        self.assertEqual(r.status_code, 200, r.text[:300])
        return r.json()


class TheSwitch(Doors):
    def test_the_switch_is_refused_until_there_is_an_income_to_start_from(
            self):
        self.household(income=None, one=False)
        r = self.save(budget_mode="one_number")
        self.assertEqual(r.status_code, 400)
        self.assertIn("One number needs an income to start from",
                      r.json()["detail"])
        self.assertNotIn("budget_mode", stored(self.tid))
        # the income and the switch in one save are taken together
        r = self.save(budgeted_income_monthly=4000.0,
                      budget_mode="one_number")
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(r.json()["budget_mode"], "one_number")
        self.assertEqual(stored(self.tid)["budget_mode"], "one_number")

    def test_a_style_that_is_not_one_is_refused(self):
        self.household(one=False)
        self.assertEqual(self.save(budget_mode="simple").status_code, 400)
        self.assertNotIn("budget_mode", stored(self.tid))

    def test_turning_the_one_number_on_and_off_keeps_category_budgets(self):
        self.household(one=False)
        before = {k: stored(self.tid).get(k) for k in CATEGORY_KEYS}
        was = self.today_full()
        self.assertEqual(self.save(budget_mode="one_number").status_code, 200)
        on = self.today_full()
        self.assertEqual(on["budget_mode"], "one_number")
        self.assertEqual(on["one_number"]["legs"]["allowed"], 3500)
        self.assertEqual({k: stored(self.tid).get(k) for k in CATEGORY_KEYS},
                         before)
        # a repeat is a no-op
        self.assertEqual(self.save(budget_mode="one_number").status_code, 200)
        self.assertEqual(self.save(budget_mode="categories").status_code, 200)
        cfg = stored(self.tid)
        self.assertNotIn("budget_mode", cfg)
        self.assertEqual({k: cfg.get(k) for k in CATEGORY_KEYS}, before)
        off = self.today_full()
        for k in ("budget_mode", "one_number", "verdict", "pace_line",
                  "month_words", "plan_line", "plan_legs", "allow",
                  "allow_kids", "plan_rows", "variable_budget"):
            self.assertEqual(off.get(k), was.get(k), k)

    def test_a_budget_save_from_a_stale_tab_leaves_the_mode(self):
        """A planner or bucket-rules form opened before the switch saves
        the figures it holds and never names the style, so it cannot turn
        the one number back off."""
        self.household()
        r = self.save(food_monthly=650.0, other_monthly=950.0,
                      custom_buckets=CATEGORY_PLAN["custom_buckets"],
                      dynamic_variable_budget=True,
                      savings_goals=[{"name": "Savings",
                                      "monthly_plan": 500}])
        self.assertEqual(r.status_code, 200, r.text[:300])
        cfg = stored(self.tid)
        self.assertEqual(cfg["budget_mode"], "one_number")
        self.assertEqual(cfg["food_monthly"], 650.0)
        d = self.today_full()
        self.assertEqual(d["budget_mode"], "one_number")
        self.assertEqual(d["one_number"]["legs"]["allowed"], 3500)

    def test_a_viewer_cannot_change_the_budget_style(self):
        self.household(one=False)
        inv = self.client.post("/api/invites", json={
            "label": "family", "password": body_fuzz.PW}).json()
        viewer = TestClient(self.app)
        self.addCleanup(viewer.close)
        r = viewer.post("/api/invite/claim", json={
            "token": inv["url"].rsplit("token=", 1)[1],
            "email": f"onev-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "family-member-pass"})
        self.assertEqual(r.status_code, 200, r.text[:300])
        r = viewer.post("/api/settings", json={"budget_mode": "one_number"})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("budget_mode", stored(self.tid))
        # and still reads which style the household uses
        self.assertEqual(self.save(budget_mode="one_number").status_code, 200)
        self.assertEqual(viewer.get("/api/today/full").json()["budget_mode"],
                         "one_number")


class OlderClients(Doors):
    def test_an_older_phone_sees_no_food_over_in_one_number_mode(self):
        """A client that knows nothing of the style reads the hero, the
        tiles and the map as it always did; none of them may name Food or
        a carve-out, and "Everything else" carries the one pool."""
        self.household()
        self.spend(700.0, "ALDER GROCERY", primary="FOOD_AND_DRINK")
        self.spend(95.0, "PINE PET SUPPLY")
        d = self.today_full()
        food, other = d["allow"]["food"], d["allow"]["other"]
        # Food: a zero row marked empty, which every client already skips
        self.assertIs(food["empty"], True)
        self.assertIs(food["zero_day"], True)
        self.assertEqual({k: food[k] for k in (
            "rate", "plan", "spent_today", "today_allowance", "left_today",
            "month_budget", "month_spent")}, dict.fromkeys((
                "rate", "plan", "spent_today", "today_allowance",
                "left_today", "month_budget", "month_spent"), 0))
        self.assertIsNone(food["daily_note"])
        self.assertIsNone(food["recover_note"])
        # Everything else: the one pool and all of the month's spending
        self.assertIs(other["empty"], False)
        self.assertEqual((other["month_budget"], other["month_spent"]),
                         (3500.0, 795.0))
        self.assertEqual(set(other), set(food))
        self.assertEqual(d["allow_kids"], [])
        self.assertEqual(d["simple"]["chips"], [])
        self.assertEqual(d["verdict"], "ON BUDGET")
        self.assertEqual(d["pace_line"], "$2,705 of $3,500 left this month")
        self.assertEqual(d["pace_line"], d["one_number"]["headline"])
        self.assertTrue(d["month_words"].startswith("of $3,500 left"))
        self.assertIsNone(d["plan_line"])
        judged = [r for r in d["plan_rows"] if r["judged"]]
        self.assertEqual([r["label"] for r in judged], ["Everything else"])
        words = " ".join(
            [r["label"] for r in d["plan_rows"]]
            + [e["name"] + " " + e["text"]
               for e in (d.get("why") or {}).get("entries", [])]
            + [str(c) for c in d.get("why_chips") or []]
            + [d["pace_line"], d["month_words"], d.get("left_label") or ""])
        self.assertNotIn("Food", words)
        self.assertNotIn("Pets", words)
        # over: still nothing about a category, and the month says by how much
        self.spend(2800.0, "PINE OUTFITTERS")
        d = self.today_full()
        self.assertEqual(d["verdict"], "OVER BUDGET")
        self.assertEqual(d["pace_line"], "Over by $95 this month")
        names = [e["name"] for e in (d.get("why") or {}).get("entries", [])]
        self.assertEqual(names, ["Everything else"])
        self.assertLessEqual(d["allow"]["other"]["left_today"], 0)

    def test_the_widget_and_the_bucket_listing_follow_the_one_number(self):
        self.household()
        self.spend(700.0, "ALDER GROCERY", primary="FOOD_AND_DRINK")
        g = self.client.get("/api/today/glance").json()
        d = self.today_full()
        self.assertEqual(g["budget_mode"], "one_number")
        self.assertEqual(g["pace_line"], d["one_number"]["headline"])
        self.assertEqual(g["day_line"], d["one_number"]["day_line"])
        self.assertEqual(g["chips"], [])
        r = self.client.get("/api/transactions", params={
            "bucket": "variable", "y": self.today.year,
            "m": self.today.month})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(self.client.get("/api/onboarding").json()
                         ["budgets_set"], True)


class Restores(Doors):
    def archive(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return export.build_zip(conn)
        finally:
            conn.close()

    def restore_into_new(self, data, *, one):
        dest, _e, tid = body_fuzz.signup(self.app, "oner")
        self.addCleanup(dest.close)
        if one:
            r = dest.post("/api/settings", json={
                "budgeted_income_monthly": 3000.0,
                "budget_mode": "one_number"})
            self.assertEqual(r.status_code, 200, r.text[:300])
        conn = tenancy.tenant_connect(tid)
        try:
            restore.restore_outcomes(conn, data)
            return budget.load_config(conn), dest
        finally:
            conn.close()

    def test_a_restored_archive_without_the_mode_reads_by_category(self):
        """An archive made by category (or before the setting existed)
        restored over a one-number household leaves no style behind: the
        restored household is the archive's, by category."""
        self.household(one=False)
        cfg, dest = self.restore_into_new(self.archive(), one=True)
        self.assertNotIn("budget_mode", cfg)
        d = dest.get("/api/today/full").json()
        self.assertEqual(d["budget_mode"], "categories")
        self.assertIsNone(d["one_number"])
        self.assertEqual(cfg["food_monthly"], 600.0)

    def test_a_restored_archive_carries_its_one_number_style(self):
        self.household()
        cfg, dest = self.restore_into_new(self.archive(), one=False)
        self.assertEqual(cfg["budget_mode"], "one_number")
        self.assertEqual({k: cfg.get(k) for k in CATEGORY_KEYS},
                         {k: stored(self.tid).get(k) for k in CATEGORY_KEYS})
        self.assertEqual(dest.get("/api/today/full").json()["budget_mode"],
                         "one_number")

    def test_a_restored_style_that_is_not_one_is_left_out(self):
        got, _lost = restore._CONFIG_SHAPES["budget_mode"]("simple")
        self.assertIs(got, restore._DROP)
        got, _lost = restore._CONFIG_SHAPES["budget_mode"]("one_number")
        self.assertEqual(got, "one_number")


if __name__ == "__main__":
    unittest.main()
