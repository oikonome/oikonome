"""The wizard's Continue, with nothing changed on the budgets step, would
write the suggestion the screen opened on. Another member may have saved
a plan of their own between that screen's read and this save, so the
condition is checked by the server under the settings row lock: a save
that says `only_if_plan_unsaved` writes nothing when a plan is kept by
then, and answers 409 `plan_saved_meanwhile` so the client re-seeds from
the stored plan. A body without the flag (an older client, the Save
button) saves as it always did."""
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.engine import budget

from .util import make_db


def _stored(conn) -> dict:
    row = conn.execute("SELECT config FROM tenant_settings").fetchone()
    return dict(row["config"]) if row and row["config"] else {}


class WizardContinueNeverWritesOverAPlanSavedMeanwhile(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        from oikonome.web import api, demoguard, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        demoguard._cache.clear()
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": tid, "role": "member",
            "email": "rowan@example.dev"}
        self.c = TestClient(app)

    def _suggestion(self, **extra):
        return self.c.post("/api/settings", json={
            "food_monthly": 300, "other_monthly": 900, **extra})

    def test_a_plan_saved_meanwhile_is_left_as_it_is(self):
        # another member saved their plan after this screen read
        r = self.c.post("/api/settings", json={
            "food_monthly": 735, "other_monthly": 1180})
        self.assertEqual(r.status_code, 200, r.text)
        r = self._suggestion(only_if_plan_unsaved=True)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["detail"]["error"], "plan_saved_meanwhile")
        cfg = _stored(self.conn)
        self.assertEqual(cfg["food_monthly"], 735)
        self.assertEqual(cfg["other_monthly"], 1180)
        self.assertNotIn("only_if_plan_unsaved", cfg)

    def test_with_no_plan_saved_the_suggestion_is_saved(self):
        r = self._suggestion(only_if_plan_unsaved=True)
        self.assertEqual(r.status_code, 200, r.text)
        cfg = _stored(self.conn)
        self.assertEqual(cfg["food_monthly"], 300)
        self.assertIs(cfg.get(budget.SAVED_BY_USER_KEY), True)
        self.assertNotIn("only_if_plan_unsaved", cfg)

    def test_a_body_without_the_flag_saves_as_before(self):
        self.c.post("/api/settings", json={
            "food_monthly": 735, "other_monthly": 1180})
        r = self._suggestion()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_stored(self.conn)["food_monthly"], 300)


if __name__ == "__main__":
    unittest.main()
