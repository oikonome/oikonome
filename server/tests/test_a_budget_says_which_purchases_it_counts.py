"""Every budget says which purchases it counts, in the server's words.

A budget row with a name and an amount tells nobody what lands in it. The
live day's plan rows carry `counts_words` — composed once on the server
(budget.budget_counts_words), printed by the page and the phone after
"Counts:" — so the two built-in budgets say what they have always
counted, and a budget of the household's own lists its categories as
people read them and its merchants as typed. A budget with nothing chosen
has no words: it counts nothing yet, and the clients say so in their own
warning row. Rows that are not budgets carry none.

Suggested budgets are named the way the category pickers name a category,
never by title-casing the stored key.
"""

import datetime as dt
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.engine import budget

from .util import add_txn, make_db, write_config


class ABudgetSaysWhichPurchasesItCounts(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        from oikonome.web import api, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": tid, "role": "owner", "email": "rowan@example.dev"}
        self.c = TestClient(app)

    def rows(self) -> dict:
        r = self.c.get("/api/today/full")
        self.assertEqual(r.status_code, 200, r.text)
        return {row["label"]: row for row in r.json()["plan_rows"]}

    def test_the_built_in_budgets_say_what_they_count(self):
        write_config(self.conn)
        rows = self.rows()
        self.assertEqual(
            rows["Food"]["counts_words"],
            "Food and Drink purchases, and the food on itemised receipts")
        self.assertEqual(
            rows["Everything else"]["counts_words"],
            "Everyday spending not counted in another budget")

    def test_a_budget_of_their_own_lists_categories_and_merchants(self):
        write_config(self.conn, custom_buckets=[
            {"name": "Pets", "parent": "other", "monthly": 80,
             "categories": ["PET_CARE_AND_SUPPLIES", "Vet visits"],
             "merchants": ["Larch Kennels"]}])
        self.assertEqual(self.rows()["Pets"]["counts_words"],
                         "Pet Care and Supplies, Vet visits, Larch Kennels")

    def test_a_budget_with_nothing_chosen_has_no_words(self):
        write_config(self.conn, custom_buckets=[
            {"name": "Hobbies", "parent": "other", "monthly": 60,
             "categories": [], "merchants": []}])
        rows = self.rows()
        # the stored budget is kept and still drawn; it only has no words
        self.assertIn("Hobbies", rows)
        self.assertIsNone(rows["Hobbies"]["counts_words"])

    def test_rows_that_are_not_budgets_carry_no_words(self):
        write_config(self.conn)
        for label, row in self.rows().items():
            if label not in ("Food", "Everything else"):
                self.assertIsNone(row["counts_words"], label)

    def test_a_one_number_month_has_no_budget_rows_to_describe(self):
        write_config(self.conn, budget_mode="one_number",
                     budgeted_income_monthly=4000)
        for label, row in self.rows().items():
            self.assertIsNone(row["counts_words"], label)

    def test_the_words_are_composed_in_one_place(self):
        words = budget.budget_counts_words({"custom_buckets": [
            {"name": "Garden", "parent": "other", "monthly": 40,
             "categories": ["HOME_IMPROVEMENT"], "merchants": []},
            # no rules and no money: not a budget at all
            {"name": "Ghost", "parent": "other", "monthly": 0}]})
        self.assertEqual(words, {
            "food": budget.FOOD_COUNTS_WORDS,
            "other": budget.OTHER_COUNTS_WORDS,
            "Garden": "Home Improvement"})


class SuggestedBudgetsUsePlainNames(unittest.TestCase):
    TODAY = dt.date(2031, 7, 15)

    def test_a_suggested_budget_is_named_as_the_pickers_name_it(self):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        add_txn(conn, dt.date(2030, 12, 3), 45.0, "Pine Grocer",
                primary="FOOD_AND_DRINK", account="chk")
        for mo in range(1, 7):
            add_txn(conn, dt.date(2031, mo, 9), 210.0, "Alder Power",
                    primary="RENT_AND_UTILITIES", account="chk")
            add_txn(conn, dt.date(2031, mo, 11), 95.0, "Larch Kennels",
                    override="Vet visits", account="chk")
        got = {c["category"]: c["name"] for c in budget.suggest_budgets(
            conn, self.TODAY)["bucket_candidates"]}
        # the joining word stays small, as every picker prints it
        self.assertEqual(got.get("RENT_AND_UTILITIES"), "Rent and Utilities")
        # a name somebody typed is theirs, untouched
        self.assertIn("Vet visits", got.values())


if __name__ == "__main__":
    unittest.main()
