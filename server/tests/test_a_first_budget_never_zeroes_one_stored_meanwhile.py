"""A first budget typed with a box left blank never zeroes a budget
another device stored in the meantime.

With no budget stored, the manual budgets form fills a blank box with
zero and sends every box. Whether a budget is stored was read before the
save; another member can store one in between, and the zero would then
overwrite their figure. A save that says `only_if_budget_unset` writes
nothing once a budget is stored by the time the server holds the settings
row lock, and answers 409 `budget_set_meanwhile`, so the client builds
its body again from the fresh read. A body without the flag (an older
client) saves as it always did."""
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from .util import make_db


def _stored(conn) -> dict:
    row = conn.execute("SELECT config FROM tenant_settings").fetchone()
    return dict(row["config"]) if row and row["config"] else {}


class AFirstBudgetNeverZeroesOneStoredMeanwhile(unittest.TestCase):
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
            "email": "sky@example.dev"}
        self.c = TestClient(app)

    def _first_budget(self, **extra):
        # food typed, everything else left blank and filled with zero
        return self.c.post("/api/settings", json={
            "food_monthly": 410, "other_monthly": 0, **extra})

    def test_a_budget_stored_meanwhile_is_left_as_it_is(self):
        r = self.c.post("/api/settings", json={
            "food_monthly": 520, "other_monthly": 1340})
        self.assertEqual(r.status_code, 200, r.text)
        r = self._first_budget(only_if_budget_unset=True)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["detail"]["error"], "budget_set_meanwhile")
        cfg = _stored(self.conn)
        self.assertEqual(cfg["food_monthly"], 520)
        self.assertEqual(cfg["other_monthly"], 1340)
        self.assertNotIn("only_if_budget_unset", cfg)

    def test_with_no_budget_stored_the_first_one_is_saved(self):
        r = self._first_budget(only_if_budget_unset=True)
        self.assertEqual(r.status_code, 200, r.text)
        cfg = _stored(self.conn)
        self.assertEqual(cfg["food_monthly"], 410)
        self.assertNotIn("only_if_budget_unset", cfg)

    def test_a_body_without_the_flag_saves_as_before(self):
        self.c.post("/api/settings", json={
            "food_monthly": 520, "other_monthly": 1340})
        r = self._first_budget()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_stored(self.conn)["other_monthly"], 0)


if __name__ == "__main__":
    unittest.main()
