"""Money a plan does not assign is called Spare, never "excess cash".

The money a plan leaves unassigned is called Spare, and says where it
goes. A row's `label` is what installed clients and the integrations
summary switch on, so it keeps its value ("Excess cash", "Everything
else", "Bills"…); the server sends beside it `title`, what a person
reads, and `key`, what a new reader switches on (specs/plain-words.md).

The invariants:

- every plan row keeps the label it had, and gains a title and a key;
- a budget a household names "food" has its own key, never the built-in
  Food's;
- the plan line reads "$900 spare", and "$200 short" for a plan that
  assigns more than comes in — never a negative amount of spare;
- the Spare row says where the money goes: it stays in checking, or the
  goal that takes what is spare at month end takes it.

Figures are invented."""

import datetime as dt
import pathlib
import re
import unittest

from oikonome.engine import budget
from oikonome.web import charts, lenses, report, todayview

from .util import add_bill, add_txn, make_db, write_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
DAY = dt.date(2026, 7, 29)


def _bucket(actual, expected, month_budget, kids=None):
    b = {"actual": actual, "expected": expected, "month_budget": month_budget}
    if kids:
        b["children"] = kids
        b["display_actual"] = actual - sum(k["actual"] for k in kids)
        b["display_expected"] = expected - sum(k["expected"] for k in kids)
        b["remaining_budget"] = month_budget - sum(k["month_budget"]
                                                   for k in kids)
    return b


def _rows(**kw):
    food = _bucket(507.0, 550.0, 700.0,
                   kids=[{"name": "food", "actual": 95.0, "expected": 90.0,
                          "month_budget": 100.0}])
    args = dict(ledger=lambda k: todayview.ledger_path(k, 2026, 3),
                pending=300.0,
                savings=lenses.lens_savings_row(
                    {"monthly_plan": 500.0, "rate_90d": 450.0}, 400.0,
                    projected="avg / mo, last 3 months"),
                excess=900.0)
    args.update(kw)
    return todayview.map_rows(
        food, _bucket(230.0, 260.0, 300.0),
        {"actual": 1250.0, "expected": 1500.0, "month_budget": 1800.0},
        **args)


class RowsKeepTheirLabelsAndGainATitleAndAKey(unittest.TestCase):
    def test_every_row_keeps_its_label_and_is_keyed(self):
        sent = todayview.sent_plan_rows(_rows())
        self.assertEqual(
            [(r["label"], r["key"], r["title"]) for r in sent],
            [("Food", "bucket:food", "Food"),
             ("food", "bucket:custom:food", "food"),
             ("Everything else", "bucket:other", "Everything else"),
             ("Bills", "bucket:fixed", "Bills"),
             ("Savings / Investment", "row:savings", "Savings / Investment"),
             ("Excess cash", "row:spare", "Spare")])

    def test_a_reader_from_before_the_title_still_finds_its_row(self):
        # an installed client folds the row it finds by this exact label
        spare = [r for r in todayview.sent_plan_rows(_rows())
                 if r["label"] == "Excess cash"]
        self.assertEqual(len(spare), 1)
        self.assertEqual(budget.BUCKET_LABELS,
                         {"food": "Food", "other": "Everything else"})

    def test_a_budget_of_the_households_never_takes_a_built_in_key(self):
        self.assertEqual(budget.bucket_key("food"), "bucket:food")
        self.assertEqual(budget.bucket_key("food", custom=True),
                         "bucket:custom:food")
        self.assertEqual(budget.bucket_key("Pets"), "bucket:custom:pets")
        self.assertEqual(budget.bucket_key(" Kids Stuff ", custom=True),
                         "bucket:custom:kids stuff")

    def test_the_one_number_row_is_everyday_spending(self):
        row = {"label": todayview.ONE_NUMBER_LABEL, "bucket": "variable"}
        self.assertEqual(todayview.row_title(row), "Everyday spending")
        self.assertEqual(todayview.row_key(row), "bucket:variable")
        self.assertEqual(todayview.ONE_NUMBER_LABEL, "Everything else")
        # beside Food, the same label is the other budget's own name
        self.assertEqual(todayview.row_title(
            {"label": "Everything else", "bucket": "other"}),
            "Everything else")

    def test_envelopes_and_the_no_bucket_rows_are_keyed(self):
        self.assertEqual(todayview.row_key(
            {"label": "Envelopes", "bucket": "envelopes"}), "row:envelopes")
        self.assertEqual(todayview.row_key({"label": "Bills"}), "row:bills")
        self.assertIsNone(todayview.row_key({"label": "Variable spending"}))

    def test_a_tile_and_a_why_entry_are_keyed_as_their_row_is(self):
        self.assertEqual(todayview.tile_words("Food"),
                         {"key": "bucket:food", "title": "Food"})
        self.assertEqual(todayview.tile_words("food", custom=True),
                         {"key": "bucket:custom:food", "title": "food"})
        self.assertEqual(
            todayview.tile_words("Everything else", one_number=True),
            {"key": "bucket:variable", "title": "Everyday spending"})


class SpareSaysWhereItGoes(unittest.TestCase):
    def _caption(self, **kw):
        return next(r["caption"] for r in _rows(**kw)
                    if r["label"] == "Excess cash")

    def test_with_no_goal_taking_it_it_stays_in_checking(self):
        self.assertEqual(
            self._caption(),
            "$900 a month your plan doesn't assign — it stays in checking")

    def test_a_goal_that_takes_all_of_what_is_spare_is_named(self):
        self.assertEqual(
            self._caption(sweep_goal={"name": "Vacation", "cap": 900.0}),
            "$900 a month your plan doesn't assign — it goes to Vacation "
            "at month end")

    def test_a_sweep_capped_below_the_spare_says_the_rest_stays(self):
        # the sweep takes at most the goal's monthly plan: the caption
        # never says the whole spare figure lands in the goal
        self.assertEqual(
            self._caption(sweep_goal={"name": "Vacation", "cap": 200.0}),
            "$900 a month your plan doesn't assign — up to $200 goes to "
            "Vacation at month end, the rest stays in checking")

    def test_several_sweep_goals_are_never_given_one_goals_name(self):
        self.assertEqual(
            self._caption(sweep_goal={"name": None, "cap": 300.0}),
            "$900 a month your plan doesn't assign — up to $300 goes to "
            "your sweep goals at month end, the rest stays in checking")

    def test_used_up_says_so(self):
        self.assertEqual(
            self._caption(excess_gone=True),
            "$900 spare · used up this month by overspending")

    def test_the_goal_and_its_cap_are_read_from_the_plans_own_sweep(self):
        goals = [{"name": "Car", "mode": "monthly", "monthly_plan": 150.0},
                 {"name": "Vacation", "mode": "sweep",
                  "monthly_plan": 200.0}]
        target = todayview.sweep_target
        self.assertEqual(target(goals, 200.0),
                         {"name": "Vacation", "cap": 200.0})
        self.assertIsNone(target(goals, 0.0))
        self.assertIsNone(target(goals[:1], 200.0))
        both = goals + [{"name": "Boat", "mode": "sweep",
                         "monthly_plan": 100.0}]
        self.assertEqual(target(both, 300.0), {"name": None, "cap": 300.0})
        # a sweep goal with no plan takes nothing, so it is not named
        idle = goals + [{"name": "Boat", "mode": "sweep",
                         "monthly_plan": 0.0}]
        self.assertEqual(target(idle, 200.0),
                         {"name": "Vacation", "cap": 200.0})


class ThePlanLineSaysSpareOrShort(unittest.TestCase):
    def _words(self, excess, **more):
        return todayview.plan_excess_words(
            {"plan_legs": {"excess": excess},
             "plan_line": {"excess": excess}, **more})

    def test_what_is_left_over_is_spare(self):
        self.assertEqual(self._words(900.0),
                         {"text": "spare", "tone": "pos", "figure": "$900",
                          "word": "spare"})

    def test_a_plan_past_its_income_is_short_never_negative_spare(self):
        w = self._words(-200.0)
        self.assertEqual((w["word"], w["tone"], w["figure"]),
                         ("short", "neg", "$200"))
        self.assertNotIn("-", w["figure"])
        self.assertNotIn("−", w["figure"])

    def test_an_installed_phone_never_prints_a_negative_shortfall(self):
        # a phone from before `word` prints the plan line's own SIGNED
        # figure in front of `text`: "-$200 short" would read as not
        # short at all, so `text` keeps the words that phone printed
        for excess in (900.0, 0.0, -200.0, -0.4):
            w = self._words(excess)
            old = f"{charts._money(excess)} {w['text']}"
            self.assertNotRegex(old, r"[-−].*short", old)
        self.assertEqual(f"{charts._money(-200.0)} "
                         f"{self._words(-200.0)['text']}",
                         "-$200 planned excess")

    def test_no_new_face_says_excess(self):
        for excess in (900.0, 0.0, -200.0):
            self.assertNotIn("excess", self._words(excess)["word"])
        for r in _rows() + _rows(excess_gone=True) + _rows(sweep_goal={"name": "Car", "cap": 100.0}):
            self.assertNotIn("xcess", r.get("caption") or "")


class TheDailyMailSaysSpare(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, today_view="detail",
                     food_monthly=400, other_monthly=300,
                     budgeted_income_monthly=3100)
        add_bill(self.conn, "Rent", 1500.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 8, 1), last_seen=dt.date(2026, 7, 1))
        add_txn(self.conn, dt.date(2026, 6, 1), 1500.0, "RENT")
        add_txn(self.conn, dt.date(2026, 7, 1), 1500.0, "RENT")
        self.d = report.gather(self.conn, DAY)
        _, self.plain, self.html = report.build(self.d)

    def tearDown(self):
        self.conn.close()

    def test_the_plan_line_ends_in_spare_in_both_bodies(self):
        self.assertRegex(self.plain, r"-> \$[\d,]+ spare")
        self.assertRegex(self.html, r"\$[\d,]+</b> spare</span>")
        for body in (self.plain, self.html):
            self.assertNotIn("planned excess", body)
            self.assertNotIn("Excess cash", body)

    def test_the_map_under_it_names_spare_and_never_excess(self):
        m = todayview.money_map(self.d)
        for r in m["rows"]:
            if r["label"] == "Excess cash":
                self.assertEqual((r["title"], r["key"]),
                                 ("Spare", "row:spare"))
        said = " ".join(m["folded"])
        self.assertIn("your plan doesn't assign", said)
        self.assertNotIn("xcess", said)


class TheDailyMailSaysShortForAPlanPastItsIncome(unittest.TestCase):
    def test_both_bodies_say_short_unsigned(self):
        conn = make_db()
        self.addCleanup(conn.close)
        # $2,000 in, $1,500 of rent and $700 of budgets: $200 short
        write_config(conn, today_view="detail", food_monthly=400,
                     other_monthly=300, budgeted_income_monthly=2000)
        add_bill(conn, "Rent", 1500.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 8, 1), last_seen=dt.date(2026, 7, 1))
        add_txn(conn, dt.date(2026, 6, 1), 1500.0, "RENT")
        add_txn(conn, dt.date(2026, 7, 1), 1500.0, "RENT")
        _, plain, html = report.build(report.gather(conn, DAY))
        self.assertIn("-> $200 short", plain)
        self.assertIn("$200</b> short</span>", html)
        for body in (plain, html):
            self.assertNotIn("planned excess", body)
            self.assertNotRegex(body, r"[-−]\$200")


class ACappedSweepIsSaidAsCappedOnEveryFace(unittest.TestCase):
    """Income $3,100 less Rent $1,500, Food $400 and Everything else $300
    leaves $900 unassigned; a sweep goal planned at $200 takes at most
    $200 of it. The mail, Today's map and the Month lens all say so."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, today_view="detail",
                     food_monthly=400, other_monthly=300,
                     budgeted_income_monthly=3100,
                     savings_goals=[{"name": "Vacation", "target": 0,
                                     "monthly_plan": 200.0, "mode": "sweep",
                                     "tokens": [], "start_balance": 0}])
        add_bill(self.conn, "Rent", 1500.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 8, 1), last_seen=dt.date(2026, 7, 1))
        add_txn(self.conn, dt.date(2026, 6, 1), 1500.0, "RENT")
        add_txn(self.conn, dt.date(2026, 7, 1), 1500.0, "RENT")

    def tearDown(self):
        self.conn.close()

    WORDS = ("up to $200 goes to Vacation at month end, the rest stays in "
             "checking")

    def test_today_and_the_mail_say_up_to_the_cap(self):
        d = report.gather(self.conn, DAY)
        self.assertIn(self.WORDS, " ".join(todayview.money_map(d)["folded"]))
        _, plain, html = report.build(d)
        self.assertIn(self.WORDS, plain)
        self.assertNotIn("it goes to Vacation", plain + html)

    def test_the_month_lens_says_up_to_the_cap(self):
        m = lenses.month_summary(self.conn, 2026, 7, today=DAY)
        caps = [r.get("caption") for r in m["plan_rows"]
                if r["label"] == "Excess cash"]
        self.assertEqual(len(caps), 1)
        self.assertIn(self.WORDS, caps[0])


class BothClientsShowTheTitleAndSwitchOnTheKey(unittest.TestCase):
    def test_neither_money_map_switches_on_the_old_label(self):
        for rel in ("webapp/src/components/MoneyMap.tsx",
                    "mobile/src/components/money-map.tsx"):
            src = (ROOT / rel).read_text()
            self.assertNotIn('label === "Excess cash"', src, rel)
            self.assertIn("isSpareRow(r)", src, rel)
            self.assertIn("planRowTitle(row)", src, rel)

    def test_the_fallback_to_the_old_label_is_one_rule_in_both(self):
        rule = re.compile(
            r"export function isSpareRow\(.*?\n}\n", re.S)
        web = rule.search((ROOT / "webapp/src/moneymath.ts").read_text())
        phone = rule.search((ROOT / "mobile/src/lib/pure.ts").read_text())
        self.assertIsNotNone(web)
        self.assertEqual(web.group(0), phone.group(0))
        self.assertIn('r.label === "Excess cash"', web.group(0))
        self.assertIn('"row:spare"', web.group(0))

    def test_no_client_string_says_excess_cash(self):
        for rel in ("webapp/src/components/BudgetPlanner.tsx",
                    "webapp/src/components/SavingsGoalsCard.tsx",
                    "mobile/src/app/budget.tsx"):
            src = (ROOT / rel).read_text()
            self.assertIsNone(re.search(r"[Ee]xcess cash \{|Excess cash <b|"
                                        r"out of excess cash", src), rel)


if __name__ == "__main__":
    unittest.main()
