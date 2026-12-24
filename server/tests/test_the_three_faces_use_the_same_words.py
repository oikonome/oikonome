"""One thing has one name on every face.

The page, the phone and the mail say a thing in the same words. Words
the server composes are printed, not rebuilt; the words a client holds
itself are the same string in both clients (specs/plain-words.md).

The invariants:

- the shared rules for a row's title, the Spare row, the plan line's
  last figure and the tight-month sentence are the same text in
  webapp/src and mobile/src;
- the words both clients print themselves are the same on each;
- the mail's words come from the functions the page's reply is built
  from.

Figures are invented."""

import datetime as dt
import pathlib
import re
import unittest

from oikonome.web import report, todayview

from .util import add_bill, add_txn, make_db, write_config

ROOT = pathlib.Path(__file__).resolve().parents[2]
DAY = dt.date(2026, 7, 29)

WEB_RULES = "webapp/src/moneymath.ts"
PHONE_RULES = "mobile/src/lib/pure.ts"
SHARED_RULES = ("planRowTitle", "isSpareRow", "planSpare", "tightMonthLine")

# words each client prints itself: (the words, a web file, a phone file)
SAME_WORDS = (
    ("Biggest spends:", "webapp/src/pages/Today.tsx",
     "mobile/src/app/(tabs)/index.tsx"),
    ("Pinned bills", "webapp/src/pages/Today.tsx",
     "mobile/src/app/(tabs)/index.tsx"),
    ("Shrink budgets when a month&apos;s income can&apos;t cover them",
     "webapp/src/components/BudgetFineTune.tsx", "mobile/src/app/budget.tsx"),
    ("monthly average —", "webapp/src/components/BudgetPlanner.tsx",
     "mobile/src/app/budget.tsx"),
    ("spare at month end", "webapp/src/components/SavingsGoalsCard.tsx",
     "mobile/src/app/budget.tsx"),
    ('"Yearly envelope"', "webapp/src/pages/Bills.tsx",
     "mobile/src/app/(tabs)/bills.tsx"),
    ('"Monthly envelope"', "webapp/src/pages/Bills.tsx",
     "mobile/src/app/(tabs)/bills.tsx"),
    ("A cap for costs that vary.", "webapp/src/pages/Bills.tsx",
     "mobile/src/app/(tabs)/bills.tsx"),
    ("past it counts as everyday spending.", "webapp/src/pages/Bills.tsx",
     "mobile/src/app/(tabs)/bills.tsx"),
    ("{LEFT_TODAY_COVERS}", "webapp/src/pages/Today.tsx",
     "mobile/src/app/(tabs)/index.tsx"),
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text()


def _const(src: str, name: str) -> str:
    m = re.search(rf"export const {name} = (.*?);\n", src, re.S)
    assert m, name
    return "".join(re.findall(r'"([^"]*)"', m.group(1)))


class TheClientsShareTheirRules(unittest.TestCase):
    def test_each_shared_rule_is_the_same_text_in_both(self):
        web, phone = _read(WEB_RULES), _read(PHONE_RULES)
        for name in SHARED_RULES:
            rule = re.compile(rf"export function {name}\(.*?\n}}\n", re.S)
            w, p = rule.search(web), rule.search(phone)
            self.assertIsNotNone(w, name)
            self.assertIsNotNone(p, name)
            self.assertEqual(w.group(0), p.group(0), name)

    def test_the_words_each_prints_itself_are_the_same(self):
        for words, web, phone in SAME_WORDS:
            self.assertIn(words, _read(web), f"{web}: {words}")
            self.assertIn(words, _read(phone), f"{phone}: {words}")

    def test_what_left_to_spend_covers_is_one_sentence_on_all_three(self):
        web = _const(_read("webapp/src/todaylayout.ts"), "LEFT_TODAY_COVERS")
        phone = _const(_read(PHONE_RULES), "LEFT_TODAY_COVERS")
        self.assertEqual(web, phone)
        self.assertEqual(web, todayview.LEFT_TODAY_COVERS)

    def test_both_money_maps_print_the_title_the_server_sent(self):
        for rel in ("webapp/src/components/MoneyMap.tsx",
                    "webapp/src/components/PlanBars.tsx",
                    "mobile/src/components/money-map.tsx"):
            src = _read(rel)
            self.assertIn("planRowTitle(row)", src, rel)
            self.assertNotIn("{row.label}", src, rel)


class TheMailPrintsTheServersWords(unittest.TestCase):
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

    def test_the_plan_line_closes_in_the_words_the_reply_carries(self):
        w = todayview.plan_excess_words(self.d)
        self.assertIn(f"-> {w['figure']} {w['word']}", self.plain)
        self.assertIn(f"{w['figure']}</b> {w['word']}</span>", self.html)

    def test_the_spare_row_reads_as_the_reply_sends_it(self):
        rows, _total = todayview.today_map(self.d)
        sent = {r["label"]: r for r in todayview.sent_plan_rows(rows)}
        spare = sent["Excess cash"]
        self.assertEqual(spare["title"], "Spare")
        # the mail folds the row into one line: the caption the page shows
        self.assertIn(spare["caption"], self.plain)
        self.assertNotIn("Excess cash", self.plain)
        self.assertNotIn("Excess cash", self.html)

    def test_what_the_number_covers_is_in_both_bodies(self):
        self.assertIn(todayview.LEFT_TODAY_COVERS, self.plain)
        self.assertIn(todayview.LEFT_TODAY_COVERS, self.html)

    def test_the_template_prints_titles_not_labels(self):
        src = _read("server/oikonome/web/templates/today_body.html")
        self.assertIn("{{ row.title or row.label }}", src)
        self.assertNotIn("{{ row.label }}", src)
        self.assertIn("Biggest spends:", src)
        self.assertIn(">Pinned bills<", src)


if __name__ == "__main__":
    unittest.main()
