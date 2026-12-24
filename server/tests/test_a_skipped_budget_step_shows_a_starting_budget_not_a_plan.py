"""A budget the app guessed is shown as a guess.

Once a finished month of history exists the first read of the settings
stores a starting budget (food and everything else, from recent
spending). The household typed none of it, yet the month is then judged
against it. So the stored guess carries its own mark, and ONE function
(`budget.budget_origin`) says whose the budget is: none, a starting
budget nobody has saved or accepted, or the household's. Skipping the
wizard's budget step is not accepting; a save, an accept, a budget of
the household's own, a planned income or the one-number style is. The
Today reply and both renders of the daily email carry the sentence, and
the setup answers (`budgets_set`, `budgets_saved_by_user`) mean what
they always meant."""
import calendar
import datetime as dt
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome import localtime
from oikonome.engine import budget
from oikonome.sync import export, restore
from oikonome.web import report

from .util import add_txn, make_db


def _today() -> dt.date:
    return localtime.now_local({}).date()


def _history(conn, months: int = 4) -> None:
    """Steady spending over `months` finished months: the seed is stored."""
    for back in range(months):
        d = _today() - dt.timedelta(days=12 + 31 * back)
        add_txn(conn, d, 140.0, "Pine Grocer", primary="FOOD_AND_DRINK")
        add_txn(conn, d, 260.0, "Cedar Hardware",
                primary="HOME_IMPROVEMENT")


def _stored(conn) -> dict:
    row = conn.execute("SELECT config FROM tenant_settings").fetchone()
    return dict(row["config"]) if row and row["config"] else {}


class _Doors(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        from oikonome.web import api, demoguard, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        demoguard._cache.clear()
        app = FastAPI()
        app.include_router(api.router)
        self.role = "owner"
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": self.tid, "role": self.role,
            "email": "rowan@example.dev"}
        self.c = TestClient(app)

    def today(self) -> dict:
        r = self.c.get("/api/today/full")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def accept(self):
        return self.c.post("/api/budget/starting/accept")


class ASkippedBudgetStepShowsAStartingBudgetNotAPlan(_Doors):
    def setUp(self):
        super().setUp()
        _history(self.conn)

    def test_a_skipped_budget_step_shows_a_starting_budget_not_a_plan(self):
        body = self.today()
        stored = _stored(self.conn)
        # the read stored the guess, dated the day it was stored
        self.assertGreater(stored["food_monthly"], 0)
        day = dt.date.fromisoformat(stored["budget_seeded_on"])
        self.assertEqual(body["budget_origin"], "starting")
        before = f"{calendar.month_name[day.month]} {day.year}"
        self.assertEqual(
            body["starting_budget"]["text"],
            f"Starting budget, guessed from your spending before {before}.")
        # skipping the wizard's step is not accepting the guess
        r = self.c.post("/api/settings",
                        json={"wizard_steps": {"budgets": "skipped"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.today()["budget_origin"], "starting")
        # …and the setup answers read exactly as before
        onb = self.c.get("/api/onboarding").json()
        self.assertTrue(onb["budgets_set"])
        self.assertTrue(onb["budgets_saved_by_user"])

    def test_no_figure_moves_when_the_guess_is_named(self):
        body = self.today()
        self.assertIn(body["verdict"],
                      ("OVER BUDGET", "UNDER BUDGET", "ON BUDGET"))
        before = (body["variable_budget"], body["verdict"])
        self.accept()
        after = self.today()
        self.assertEqual((after["variable_budget"], after["verdict"]),
                         before)

    def test_a_saved_plan_is_the_households(self):
        self.today()
        r = self.c.post("/api/settings", json={
            "food_monthly": 450, "other_monthly": 700,
            "custom_buckets": []})
        self.assertEqual(r.status_code, 200, r.text)
        body = self.today()
        self.assertEqual(body["budget_origin"], "yours")
        self.assertIsNone(body["starting_budget"])

    def test_a_budget_of_their_own_or_a_planned_income_is_the_households(
            self):
        self.today()
        for change in (
                {"custom_buckets": [
                    {"name": "Fuel", "parent": "other", "monthly": 90,
                     "categories": ["TRANSPORTATION"], "merchants": []}]},
                {"budgeted_income_monthly": 4200}):
            with budget.config_txn(self.conn) as cfg:
                cfg.pop("custom_buckets", None)
                cfg.pop("budgeted_income_monthly", None)
                cfg.update(change)
            self.assertEqual(budget.budget_origin(self.conn), "yours",
                             change)
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budgeted_income_monthly", None)
        self.assertEqual(budget.budget_origin(self.conn), "starting")

    def test_one_number_is_a_style_a_person_chose(self):
        self.today()
        with budget.config_txn(self.conn) as cfg:
            cfg[budget.BUDGET_MODE_KEY] = "one_number"
        # with no income the style has no number: nothing is set
        self.assertEqual(budget.budget_origin(self.conn), "none")
        with budget.config_txn(self.conn) as cfg:
            cfg["income_scenarios"] = [
                {"name": "Pay", "amount": 2100, "cadence": "biweekly"}]
            cfg["active_scenario"] = "Pay"
        if budget.budgets_set(self.conn):
            self.assertEqual(budget.budget_origin(self.conn), "yours")
        self.assertIsNone(budget.starting_budget(self.conn))

    def test_no_stored_budget_has_no_origin(self):
        empty = make_db()
        self.addCleanup(empty.close)
        self.assertEqual(budget.budget_origin(empty), "none")
        self.assertIsNone(budget.starting_budget(empty))

    def test_figures_seeded_before_the_mark_never_read_as_starting(self):
        self.today()
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(budget.SEEDED_ON_KEY)
        body = self.today()
        self.assertEqual(body["budget_origin"], "yours")
        self.assertIsNone(body["starting_budget"])

    def test_a_restored_starting_budget_is_still_one(self):
        self.today()
        with budget.config_txn(self.conn) as cfg:
            cfg["wizard_steps"] = {"budgets": "skipped"}
        seeded = _stored(self.conn)["budget_seeded_on"]
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, export.build_zip(self.conn))
        self.assertEqual(_stored(dest).get("budget_seeded_on"), seeded)
        self.assertEqual(budget.budget_origin(dest), "starting")

    def test_a_restored_mark_that_is_not_a_day_is_dropped(self):
        self.today()
        with budget.config_txn(self.conn) as cfg:
            cfg[budget.SEEDED_ON_KEY] = ["2026", 11]
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, export.build_zip(self.conn))
        self.assertNotIn("budget_seeded_on", _stored(dest))
        self.assertEqual(budget.budget_origin(dest), "yours")

    def test_restored_figures_without_a_mark_are_not_the_places_guess(self):
        # the archive's figures were set by hand and carry no seed mark;
        # the place restored into had stored a guess of its own. The mark
        # belongs to the figures it was stored with, so it goes with them.
        self.today()
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(budget.SEEDED_ON_KEY)
            cfg["food_monthly"] = 615
        self.assertEqual(budget.budget_origin(self.conn), "yours")
        dest = make_db()
        self.addCleanup(dest.close)
        _history(dest)
        budget.load_config(dest)
        self.assertEqual(budget.budget_origin(dest), "starting")
        restore.restore_zip(dest, export.build_zip(self.conn))
        self.assertEqual(_stored(dest)["food_monthly"], 615)
        self.assertNotIn("budget_seeded_on", _stored(dest))
        self.assertEqual(budget.budget_origin(dest), "yours")

    def test_a_restored_guess_is_not_labelled_by_the_places_saved_plan(self):
        # the archive was taken while its budget was still the app's
        # guess; the place restored into has since saved a plan of its
        # own. The figures come from the archive, so the saved mark the
        # destination carried must not relabel the guess as the household's.
        self.today()
        self.assertEqual(budget.budget_origin(self.conn), "starting")
        dest = make_db()
        self.addCleanup(dest.close)
        with budget.config_txn(dest) as cfg:
            cfg["food_monthly"] = 480
            cfg["other_monthly"] = 1250
            budget.mark_saved_by_user(cfg)
        self.assertEqual(budget.budget_origin(dest), "yours")
        restore.restore_zip(dest, export.build_zip(self.conn))
        self.assertNotIn(budget.SAVED_BY_USER_KEY, _stored(dest))
        self.assertEqual(budget.budget_origin(dest), "starting")
        self.assertIsNotNone(budget.starting_budget(dest))

    def test_a_restored_saved_plan_stays_the_households(self):
        # the other direction: the archive's plan was saved by a person,
        # the destination holds an unsaved guess. The archive's mark wins.
        self.today()
        with budget.config_txn(self.conn) as cfg:
            budget.mark_saved_by_user(cfg)
        self.assertEqual(budget.budget_origin(self.conn), "yours")
        dest = make_db()
        self.addCleanup(dest.close)
        _history(dest)
        budget.load_config(dest)
        self.assertEqual(budget.budget_origin(dest), "starting")
        restore.restore_zip(dest, export.build_zip(self.conn))
        self.assertIs(_stored(dest).get(budget.SAVED_BY_USER_KEY), True)
        self.assertEqual(budget.budget_origin(dest), "yours")

    def test_the_daily_email_says_it_is_a_starting_budget(self):
        self.today()
        d = report.gather(self.conn, _today())
        line = d["starting_budget"]["email"]
        self.assertRegex(
            line, r"^This is a starting budget guessed from your spending "
                  r"before [A-Z][a-z]+ \d{4} — review it in the app\.$")
        _subject, plain, html = report.build(d)
        self.assertIn(line, plain)
        self.assertIn(line.replace("—", "&mdash;") if "&mdash;" in html
                      else line, html)
        # once it is the household's, neither render says so
        budget.accept_starting_budget(self.conn)
        _subject, plain, html = report.build(
            report.gather(self.conn, _today()))
        self.assertNotIn("starting budget", plain)
        self.assertNotIn("starting budget", html)

    def test_a_past_day_carries_no_starting_line(self):
        self.today()
        day = (_today() - dt.timedelta(days=40)).isoformat()
        body = self.c.get(f"/api/today/full?date={day}").json()
        self.assertIsNone(body["starting_budget"])


class LooksRightKeepsTheStartingBudget(_Doors):
    def setUp(self):
        super().setUp()
        _history(self.conn)
        self.today()

    def _log(self) -> list[str]:
        return [r["summary"] for r in self.conn.execute(
            "SELECT summary FROM activity_log ORDER BY at").fetchall()]

    def test_the_owner_accepts_and_a_repeat_changes_nothing(self):
        r = self.accept()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"ok": True, "budget_origin": "yours"})
        self.assertIs(_stored(self.conn)[budget.SAVED_BY_USER_KEY], True)
        self.assertEqual(self.today()["budget_origin"], "yours")
        kept = [s for s in self._log() if "starting budget" in s]
        self.assertEqual(len(kept), 1, self._log())
        # a stale tab taps it again: same answer, nothing written twice
        r = self.accept()
        self.assertEqual(r.json(), {"ok": True, "budget_origin": "yours"})
        self.assertEqual(
            len([s for s in self._log() if "starting budget" in s]), 1)

    def test_a_member_may_accept(self):
        self.role = "member"
        self.assertEqual(self.accept().status_code, 200)
        self.assertEqual(budget.budget_origin(self.conn), "yours")

    def test_a_viewer_and_a_collector_token_are_refused(self):
        self.role = "viewer"
        self.assertEqual(self.accept().status_code, 403)
        self.assertEqual(budget.budget_origin(self.conn), "starting")

    def test_the_demonstration_household_is_refused(self):
        with budget.config_txn(self.conn) as cfg:
            cfg["demo_mode"] = True
        from oikonome.web import demoguard
        demoguard._cache.clear()
        self.addCleanup(demoguard._cache.clear)
        r = self.accept()
        self.assertEqual(r.status_code, 403)
        self.assertEqual(budget.budget_origin(self.conn), "starting")

    def test_accepting_a_budget_that_is_not_a_starting_one_writes_nothing(
            self):
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(budget.SEEDED_ON_KEY)
        r = self.accept()
        self.assertEqual(r.json(), {"ok": True, "budget_origin": "yours"})
        self.assertNotIn(budget.SAVED_BY_USER_KEY, _stored(self.conn))
        self.assertEqual(self._log(), [])


class TheSeedMarksItselfOnlyWhenItSuppliedAFigure(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def _early_history(self):
        """A ledger a few days old: the seed is provisional."""
        for back in (1, 2, 3):
            add_txn(self.conn, _today() - dt.timedelta(days=back), 40.0,
                    "Pine Grocer", primary="FOOD_AND_DRINK")

    def test_a_stored_seed_carries_the_day_it_was_stored(self):
        _history(self.conn)
        cfg = budget.load_config(self.conn)
        self.assertEqual(cfg["budget_seeded_on"], _today().isoformat())
        self.assertEqual(_stored(self.conn)["budget_seeded_on"],
                         _today().isoformat())
        # a later load neither moves nor rewrites it
        with budget.config_txn(self.conn) as c:
            c["budget_seeded_on"] = "2001-02-03"
        budget.load_config(self.conn)
        self.assertEqual(_stored(self.conn)["budget_seeded_on"],
                         "2001-02-03")

    def test_a_provisional_seed_is_neither_stored_nor_marked(self):
        self._early_history()
        cfg = budget.load_config(self.conn)
        self.assertGreater(cfg["food_monthly"], 0)
        self.assertNotIn("budget_seeded_on", cfg)
        self.assertNotIn("budget_seeded_on", _stored(self.conn))
        self.assertEqual(budget.budget_origin(self.conn), "none")

    def test_an_unrelated_save_beside_a_provisional_seed_stores_no_mark(
            self):
        self._early_history()
        with budget.config_txn(self.conn) as cfg:
            cfg["theme"] = "dark"
        stored = _stored(self.conn)
        self.assertEqual(stored.get("theme"), "dark")
        self.assertNotIn("budget_seeded_on", stored)
        self.assertNotIn("food_monthly", stored)

    def test_a_provisional_seed_that_later_persists_is_marked_then(self):
        self._early_history()
        budget.load_config(self.conn)
        self.assertNotIn("budget_seeded_on", _stored(self.conn))
        _history(self.conn)
        budget.load_config(self.conn)
        self.assertEqual(_stored(self.conn)["budget_seeded_on"],
                         _today().isoformat())
        self.assertEqual(budget.budget_origin(self.conn), "starting")

    def test_figures_another_writer_stored_meanwhile_are_not_a_guess(self):
        _history(self.conn)
        real = budget._seed_config

        def slow_seed(conn, *a, **kw):
            seed = real(conn, *a, **kw)
            # while the seed was being worked out, a person saved a plan
            conn.execute(
                "INSERT INTO tenant_settings (config) VALUES (%s::jsonb) "
                "ON CONFLICT (tenant_id) DO UPDATE "
                "SET config = EXCLUDED.config",
                ('{"food_monthly": 410, "other_monthly": 620, '
                 '"budgets_saved_by_user": true}',))
            return seed

        with mock.patch.object(budget, "_seed_config", slow_seed):
            cfg = budget.load_config(self.conn)
        self.assertEqual((cfg["food_monthly"], cfg["other_monthly"]),
                         (410, 620))
        self.assertNotIn("budget_seeded_on", _stored(self.conn))
        self.assertEqual(budget.budget_origin(self.conn), "yours")

    def test_a_seed_that_fills_only_the_missing_figure_is_marked(self):
        _history(self.conn)
        budget.save_config(self.conn, {"food_monthly": 300})
        budget.load_config(self.conn)
        stored = _stored(self.conn)
        self.assertEqual(stored["food_monthly"], 300)
        self.assertGreater(stored["other_monthly"], 0)
        self.assertEqual(stored["budget_seeded_on"], _today().isoformat())


if __name__ == "__main__":
    unittest.main()
