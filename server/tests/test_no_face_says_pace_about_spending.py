"""Spending is never called "pace".

No screen, email, push or text message uses the word "pace" for spending.
Spending is "over plan so far", "under plan so far" or "on plan"; a goal
is "on track" or "behind schedule"; the forecast spends "as you usually
do". The one use left is income that arrives slowly, which is not
spending (specs/plain-words.md).

Two scans: every sentence the server composes for a household over, under
and on its plan, and the words both clients carry in their own source.
Figures are invented."""

import pathlib
import re
import unittest

from oikonome.notify import render
from oikonome.web import lenses, report, todayview

from .util import TODAY, add_ledger_history, add_txn, make_db, write_config

APP = pathlib.Path(__file__).resolve().parents[2]
PACE = re.compile(r"\bpace[ds]?\b", re.I)
# income that comes in slowly is said to arrive "at its slow pace"
ALLOWED = re.compile(r"slow pace", re.I)


def _strings(node, out):
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, dict):
        for v in node.values():
            _strings(v, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            _strings(v, out)
    return out


class ServerComposedText(unittest.TestCase):
    def _household(self, spent):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn, food_monthly=900, other_monthly=300,
                     custom_buckets=[{"name": "Gadgets", "parent": "other",
                                      "monthly": 100, "categories": [],
                                      "merchants": ["Pine Outfitters"]}])
        add_ledger_history(conn, TODAY)
        if spent:
            add_txn(conn, TODAY.replace(day=3), spent, "PINE OUTFITTERS")
        return conn

    def _said(self, conn):
        st = report.gather(conn, TODAY)
        ctx = todayview.build_context(st)
        rows, total = todayview.today_map(st)
        subject, plain, html = report.build(st)[:3]
        month = lenses.month_summary(conn, TODAY.year, TODAY.month,
                                     today=TODAY)
        said = [subject, plain, re.sub(r"<[^>]+>", " ", html),
                render.short_daily(st), render.push_daily(st)]
        day = ctx["day"]
        _strings([day["headline"], day["pace_line"], day["month_words"],
                  day["left_label"], day["allow_tiles"], st.get("why"),
                  [r.get("detail") for r in st.get("reasons") or []],
                  [r.get("status") for r in rows], total.get("status"),
                  month.get("variance_text"), month.get("pace_label"),
                  month.get("projection"), month.get("verdict_label")],
                 said)
        return st, said

    def test_over_under_and_on_plan_never_say_pace(self):
        seen = set()
        for spent in (800.0, 0.0, 560.0, 1500.0):
            st, said = self._said(self._household(spent))
            seen.add(st["verdict"])
            for text in said:
                for hit in PACE.finditer(text):
                    around = text[max(0, hit.start() - 40):hit.end() + 20]
                    self.assertTrue(ALLOWED.search(around),
                                    f"spent {spent}: …{around}…")
        self.assertEqual(seen, {"OVER BUDGET", "UNDER BUDGET", "ON BUDGET"})

    def test_the_words_that_took_its_place(self):
        st, said = self._said(self._household(800.0))
        day = todayview.build_context(st)["day"]
        self.assertRegex(day["pace_line"], r"^\$[\d,]+ over plan so far$")
        self.assertTrue(any(re.search(r"over plan so far", t) for t in said))
        self.assertRegex(render.short_daily(st),
                         r"\n(Food|Everything else): \$[\d,]+ over plan "
                         r"so far\.")
        st, _ = self._said(self._household(560.0))
        day = todayview.build_context(st)["day"]
        self.assertEqual(day["pace_line"],
                         f"on plan · day {TODAY.day} of 31")
        self.assertEqual(todayview.MONTH_END_NOTE.split(" and ")[-1],
                         "spending as you usually do")


class ClientSources(unittest.TestCase):
    PHRASES = re.compile(
        r"\b(on|off|over|under|vs|usual|today's) pace\b|\bpace for\b", re.I)
    COMMENT = re.compile(r"^\s*(//|\*|/\*|\{/\*|\{#|#)")

    def _lines(self):
        roots = [APP / "webapp/src", APP / "mobile/src",
                 APP / "mobile/targets",
                 APP / "server/oikonome/web/templates"]
        for root in roots:
            for path in sorted(root.rglob("*")):
                if (path.suffix not in (".ts", ".tsx", ".swift", ".html")
                        or path.name == "api.generated.ts"):
                    continue
                block = False
                for n, line in enumerate(
                        path.read_text(encoding="utf-8").splitlines(), 1):
                    # comments explain the code; only printed words count
                    opens = ("{#" in line and "#}" not in line) or (
                        "/*" in line and "*/" not in line)
                    if block or opens or self.COMMENT.match(line):
                        block = (block or opens) and not (
                            "#}" in line or "*/" in line)
                        continue
                    yield path, n, line

    def test_no_screen_carries_a_pace_phrase(self):
        hits = [f"{p.relative_to(APP)}:{n}: {line.strip()}"
                for p, n, line in self._lines() if self.PHRASES.search(line)]
        self.assertEqual(hits, [])

    def test_a_goal_is_on_track_or_behind_schedule_on_both_clients(self):
        for rel in ("webapp/src/components/TodayCards.tsx",
                    "mobile/src/components/today-cards.tsx",
                    "server/oikonome/web/templates/today_body.html"):
            text = (APP / rel).read_text(encoding="utf-8")
            self.assertIn("on track for ", text, rel)
            self.assertIn("behind schedule for ", text, rel)
        for rel in ("webapp/src/todaylayout.ts", "mobile/src/lib/pure.ts"):
            self.assertIn("} on track`",
                          (APP / rel).read_text(encoding="utf-8"), rel)


if __name__ == "__main__":
    unittest.main()
