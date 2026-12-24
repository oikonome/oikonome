"""Two plan figures say in plain words what they are.

A month whose income, after the bills scheduled in it, cannot cover the
budgets has them shrunk — and says so in one sentence, with both figures. The plan line's bills are a
monthly average, and say so beside this month's own (specs/plain-words.md).

The invariants:

- one server sentence for a tight month, sent as `variable_scale.text`
  and printed by the page, the phone and both mails;
- no face says "auto-scaled", "dynamic budget" or "evened out";
- a client on a server from before the sentence prints the words it had.

Figures are invented."""

import datetime as dt
import pathlib
import re
import unittest

from oikonome.web import report, todayview
from oikonome.web.schemas import today as today_schema

from .util import add_bill, add_txn, make_db, write_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
DAY = dt.date(2026, 7, 29)

OLD_WORDS = ("auto-scaled", "dynamic budget", "Dynamic budget", "evened out",
             "adapts to the month")
FACES = ("webapp/src/pages/Today.tsx", "webapp/src/pages/Budget.tsx",
         "webapp/src/pages/MonthLens.tsx",
         "webapp/src/components/BudgetFineTune.tsx",
         "webapp/src/components/BudgetPlanner.tsx",
         "webapp/src/components/BudgetHistoryCard.tsx",
         "mobile/src/app/(tabs)/index.tsx", "mobile/src/app/month.tsx",
         "mobile/src/app/budget.tsx")
TOGGLE = "Shrink budgets when a month&apos;s income can&apos;t cover them"


def _said(src: str) -> str:
    """A client source without its comments, and without the one sentence
    kept for a server from before `variable_scale.text`."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    return re.sub(r"tightMonthLine\(d\.variable_scale,\s*`[^`]*`\)", "", src)


class ATightMonthSaysSoInOneSentence(unittest.TestCase):
    def test_the_sentence_gives_what_income_covers_of_the_budgets(self):
        self.assertEqual(
            todayview.tight_month_text(
                {"factor": 0.8444, "static_total": 1800.0,
                 "available": 1520.0}),
            "Tight month: after bills, income covers $1,520 of your $1,800 "
            "budgets.")

    def test_a_month_that_was_not_shrunk_says_nothing(self):
        self.assertIsNone(todayview.tight_month_text(None))

    def test_the_reply_carries_the_sentence_beside_the_figures(self):
        fields = today_schema.VariableScale.model_fields
        self.assertEqual(set(fields),
                         {"factor", "static_total", "available", "text"})
        self.assertFalse(fields["text"].is_required())


class TheDailyMailSaysIt(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, today_view="detail",
                     dynamic_variable_budget=True,
                     budgeted_income_monthly=3000)
        add_bill(self.conn, "Rent", 1500.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 8, 1), last_seen=dt.date(2026, 7, 1))
        add_txn(self.conn, dt.date(2026, 6, 1), 1500.0, "RENT")
        add_txn(self.conn, dt.date(2026, 7, 1), 1500.0, "RENT")
        self.d = report.gather(self.conn, DAY)
        _, self.plain, self.html = report.build(self.d)

    def tearDown(self):
        self.conn.close()

    def test_both_bodies_print_the_servers_sentence(self):
        scale = self.d["variable_scale"]
        self.assertIsNotNone(scale, "the fixture is a tight month")
        want = todayview.tight_month_text(scale)
        self.assertTrue(want.startswith("Tight month: after bills, income "
                                        "covers $"))
        self.assertIn(want, self.plain)
        self.assertIn(want, self.html)

    def test_neither_body_says_the_old_words(self):
        for body in (self.plain, self.html):
            for old in OLD_WORDS:
                self.assertNotIn(old, body)


class TheBillsAreAMonthlyAverage(unittest.TestCase):
    def test_a_lighter_and_a_heavier_month_say_monthly_average(self):
        base = {"avg_bills": 1600.0, "one_number": None}
        self.assertEqual(
            todayview.bills_weight({**base, "scheduled_month": 940.0}),
            "monthly average; this month lighter: $940")
        self.assertEqual(
            todayview.bills_weight({**base, "scheduled_month": 2700.0}),
            "monthly average; this month heavier: $2,700")


class NoFaceSaysTheOldWords(unittest.TestCase):
    def test_no_client_face_says_them(self):
        for rel in FACES:
            said = _said((ROOT / rel).read_text())
            for old in OLD_WORDS:
                self.assertNotIn(old, said, f"{rel}: {old}")

    def test_no_server_sentence_says_them(self):
        for rel in ("server/oikonome/web/report.py",
                    "server/oikonome/web/lens_email.py",
                    "server/oikonome/web/api_bills.py",
                    "server/oikonome/web/templates/today_body.html"):
            src = (ROOT / rel).read_text()
            for old in OLD_WORDS:
                self.assertNotIn(old, src, f"{rel}: {old}")

    def test_the_setting_says_what_it_does_on_both_clients(self):
        for rel in ("webapp/src/components/BudgetFineTune.tsx",
                    "mobile/src/app/budget.tsx"):
            self.assertIn(TOGGLE, (ROOT / rel).read_text(), rel)

    def test_an_older_server_still_gets_a_sentence(self):
        rule = re.compile(r"export function tightMonthLine\(.*?\n}\n", re.S)
        web = rule.search((ROOT / "webapp/src/moneymath.ts").read_text())
        phone = rule.search((ROOT / "mobile/src/lib/pure.ts").read_text())
        self.assertIsNotNone(web)
        self.assertEqual(web.group(0), phone.group(0))
        self.assertIn("scale.text || oldWords", web.group(0))


if __name__ == "__main__":
    unittest.main()
