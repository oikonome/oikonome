"""A settings save never drops what a person typed and answers as if it
were kept.

The hand-entered assets, the savings goals and the income scenarios each
have a row cap, and their names a length cap. Over either, the save is
refused in words that name the limit; it must not keep the first rows and
say "saved", nor cut two long names into one key, which would merge a
goal's history (or an asset's "owned since") into its neighbour's.
"""

import os
import unittest
import uuid

from fastapi.testclient import TestClient

from .util import _ensure_db


class SettingsListCapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web.app import app
        cls.c = TestClient(app)
        cls.c.post("/api/signup", data={
            "email": f"listcap-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})

    def _save(self, key, rows):
        return self.c.post("/api/settings", json={key: rows})

    def _stored(self, key):
        return self.c.get("/api/settings").json().get(key) or []

    def test_one_asset_over_the_cap_is_refused_and_nothing_changes(self):
        ok = [{"name": f"Asset {i}", "kind": "other", "value": 100 + i}
              for i in range(30)]
        self.assertEqual(self._save("manual_assets", ok).status_code, 200)
        r = self._save("manual_assets", ok + [
            {"name": "One more", "kind": "vehicle", "value": 900}])
        self.assertEqual(r.status_code, 400)
        self.assertIn("30", r.json()["detail"])
        self.assertEqual(len(self._stored("manual_assets")), 30)

    def test_goals_and_scenarios_over_their_caps_are_refused(self):
        goals = [{"name": f"Goal {i}", "target": 1000, "account_id": "x"}
                 for i in range(31)]
        r = self._save("savings_goals", goals)
        self.assertEqual(r.status_code, 400)
        self.assertIn("30", r.json()["detail"])
        scen = [{"name": f"Job {i}", "take_home": 1500,
                 "cadence": "biweekly"} for i in range(21)]
        r = self._save("income_scenarios", scen)
        self.assertEqual(r.status_code, 400)
        self.assertIn("20", r.json()["detail"])

    def test_the_plans_own_savings_goal_rides_beside_thirty_named_ones(self):
        # the planner and the wizard post every named goal plus the plan's
        # own Savings row with the rest of the budget: that row is the
        # plan's, not one of the 30 the goals card keeps
        named = [{"name": f"Fund {i}", "target": 2000, "account_id": "x"}
                 for i in range(30)]
        plan = {"name": "Savings", "target": 0, "tokens": [],
                "start_balance": 0, "monthly_plan": 150}
        r = self.c.post("/api/settings", json={
            "food_monthly": 420, "savings_goals": named + [plan]})
        self.assertEqual(r.status_code, 200)
        got = self._stored("savings_goals")
        self.assertEqual(len(got), 31)
        self.assertEqual(r.json()["food_monthly"], 420)
        # a 31st NAMED goal is still refused, the plan's row or not
        r = self._save("savings_goals", named + [
            {"name": "Fund extra", "target": 2000, "account_id": "x"}, plan])
        self.assertEqual(r.status_code, 400)

    def test_a_name_over_sixty_characters_is_refused_not_cut(self):
        stem = "A very long name for a thing the household keeps " + "x" * 11
        self.assertEqual(len(stem), 60)
        for key, row in (
                ("manual_assets", {"kind": "other", "value": 10}),
                ("savings_goals", {"target": 500, "account_id": "x"}),
                ("income_scenarios", {"take_home": 900,
                                      "cadence": "monthly"})):
            r = self._save(key, [{"name": stem + " one", **row},
                                 {"name": stem + " two", **row}])
            self.assertEqual(r.status_code, 400, key)
            self.assertIn("60", r.json()["detail"])
        # sixty exactly is kept as typed
        r = self._save("manual_assets",
                       [{"name": stem, "kind": "other", "value": 10}])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored("manual_assets")[0]["name"], stem)


if __name__ == "__main__":
    unittest.main()
