"""Whose budget it is (budget.budget_origin) rests on two stored marks:
the day the first-run seed was stored (`budget_seeded_on`) and the mark a
person's save or accept leaves (`budgets_saved_by_user`). Only the seed
writes the first and only a save or the accept door writes the second.

- The settings read carries neither (the Today reply says what they
  mean), and the settings save takes neither: a member or a viewer
  cannot relabel the household's saved budget as a guess, or a guess as
  the household's, by posting the key.
- Accepting a starting budget while a planner save lands keeps both
  writes: the save's figures, and a budget that reads as the
  household's.

Figures are invented."""
import threading

from oikonome.engine import budget

from .test_a_skipped_budget_step_shows_a_starting_budget_not_a_plan import (
    _Doors, _history, _stored)


class TheMarksAreNotSettings(_Doors):
    def setUp(self):
        super().setUp()
        _history(self.conn)
        self.assertEqual(self.today()["budget_origin"], "starting")

    def test_the_settings_read_carries_neither_mark(self):
        for role in ("owner", "member", "viewer"):
            self.role = role
            body = self.c.get("/api/settings").json()
            self.assertNotIn(budget.SEEDED_ON_KEY, body, role)
            self.assertNotIn(budget.SAVED_BY_USER_KEY, body, role)

    def test_posting_a_mark_changes_nothing(self):
        before = _stored(self.conn)
        for role in ("owner", "member"):
            self.role = role
            for body in ({budget.SEEDED_ON_KEY: None},
                         {budget.SEEDED_ON_KEY: "2020-01-01"},
                         {budget.SAVED_BY_USER_KEY: True}):
                self.c.post("/api/settings", json=body)
                after = _stored(self.conn)
                self.assertEqual(after.get(budget.SEEDED_ON_KEY),
                                 before[budget.SEEDED_ON_KEY], (role, body))
                self.assertNotIn(budget.SAVED_BY_USER_KEY, after,
                                 (role, body))
        self.role = "owner"
        self.assertEqual(self.today()["budget_origin"], "starting")


class AnAcceptRacingAPlannerSaveKeepsBoth(_Doors):
    """The accept takes the settings row lock (config_txn) and reads the
    budget's origin under it, so a save in flight is either wholly before
    it or wholly after it: no figure and no mark is lost."""

    def setUp(self):
        super().setUp()
        _history(self.conn)
        self.assertEqual(self.today()["budget_origin"], "starting")

    def _accept_behind(self, write):
        """Post the accept while `write` holds the row lock; the accept
        must wait for it, then answer."""
        out = {}

        def go():
            out["r"] = self.accept()
        t = threading.Thread(target=go)
        with budget.config_txn(self.conn) as cfg:
            write(cfg)
            t.start()
            t.join(1.0)
            # still waiting on the lock this save holds
            self.assertTrue(t.is_alive())
        t.join(30)
        self.assertFalse(t.is_alive())
        self.assertEqual(out["r"].status_code, 200, out["r"].text)
        return out["r"].json()

    def test_a_planner_save_first_keeps_its_figures(self):
        def planner(cfg):
            cfg["food_monthly"] = 615.0
            budget.mark_saved_by_user(cfg)
        r = self._accept_behind(planner)
        self.assertEqual(r["budget_origin"], "yours")
        stored = _stored(self.conn)
        self.assertEqual(stored["food_monthly"], 615.0)
        self.assertIs(stored[budget.SAVED_BY_USER_KEY], True)
        self.assertEqual(self.today()["budget_origin"], "yours")

    def test_an_unrelated_save_first_still_lets_the_accept_land(self):
        r = self._accept_behind(lambda cfg: cfg.update(today_view="detail"))
        self.assertEqual(r["budget_origin"], "yours")
        stored = _stored(self.conn)
        self.assertEqual(stored["today_view"], "detail")
        self.assertIs(stored[budget.SAVED_BY_USER_KEY], True)

    def test_a_save_after_the_accept_keeps_the_mark(self):
        self.assertEqual(self.accept().status_code, 200)
        # a stale tab posts the whole settings document back: the marks
        # are not in it, and the save keeps them
        doc = self.c.get("/api/settings").json()
        r = self.c.post("/api/settings", json={"today_view": "detail",
                                               **{k: doc[k] for k in (
                                                   "theme",) if k in doc}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIs(_stored(self.conn)[budget.SAVED_BY_USER_KEY], True)
        self.assertEqual(self.today()["budget_origin"], "yours")
