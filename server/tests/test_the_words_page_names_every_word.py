"""Every word the app uses for a plan can be looked up in one place.

Help has one page, "What the words mean", that names every word the
pages, the phone and the mails use for how a month is going and what a
plan holds, each with how its figure is made (specs/plain-words.md). The
other guides use the same words, and link to it.

The invariants:

- the page ships as guide `words`, and every guide id that existed
  keeps its id;
- it names every word the server composes a verdict from, and every
  word a row or a setting is titled with;
- no guide still teaches the words that were retired.
"""

import pathlib
import re
import unittest

from oikonome.web import help as help_mod
from oikonome.web import todayview

ROOT = pathlib.Path(__file__).resolve().parents[2]
GUIDES = ROOT / "docs" / "guides"

WORDS = (
    "On plan", "Under plan so far", "Over plan so far", "Over budget",
    "Heading over budget", "Within budget", "Starting budget",
    "Left to spend today", "Everyday spending", "Everything else",
    "monthly average", "Pinned bills", "Monthly envelope",
    "Yearly envelope", "Spare", "short", "used up this month",
    "Tight month", "Shrink budgets when a month's income can't cover them",
    "Biggest spends", "on track", "behind", "every month",
    "From what's spare at month end", "Cash timeline", "low point",
    "Monthly budget",
)

RETIRED = (
    "over pace", "under pace", "on pace", "off pace", "today's pace",
    "Excess cash", "excess cash", "planned excess", "auto-scaled",
    "dynamic budget", "evened out", "money map", "Driving it",
    "variable spending", "everyday purchases", "safe to spend",
    "Annual envelope", "annual envelope", "(sweep)", "(fixed plan)",
)

KEPT_IDS = ("today", "forecast-record", "lenses", "concepts", "budget",
            "bills", "money-map", "cash-flow", "debt", "transactions",
            "merchants", "rules", "net-worth", "retirement", "business",
            "accounts", "people", "owners", "reimbursements", "receipts",
            "alerts", "assistant", "security", "continuity-packet",
            "import-history")


def _text(path: pathlib.Path) -> str:
    return " ".join(path.read_text().split())


class TheWordsPage(unittest.TestCase):
    def test_it_ships_as_the_guide_words_and_no_id_moved(self):
        self.assertIn("words", help_mod._GUIDE_ORDER)
        self.assertTrue((GUIDES / "words.md").exists())
        for gid in KEPT_IDS:
            self.assertIn(gid, help_mod._GUIDE_ORDER, gid)
            self.assertTrue((GUIDES / f"{gid}.md").exists(), gid)

    def test_it_names_every_word(self):
        page = _text(GUIDES / "words.md")
        for word in WORDS:
            self.assertIn(word, page, word)

    def test_it_names_every_word_the_server_writes_a_verdict_in(self):
        page = _text(GUIDES / "words.md")
        for labels in todayview._VERDICT_LABELS.values():
            for label in (labels.values() if isinstance(labels, dict)
                          else [labels]):
                self.assertIn(label, page, label)
        for label in (todayview.STARTING_BUDGET_LABEL,
                      todayview.MONTH_SPENT_LABEL,
                      todayview.ONE_NUMBER_WITHIN_LABEL,
                      todayview.SPARE_TITLE, todayview.ONE_NUMBER_TITLE):
            self.assertIn(label, page, label)

    def test_it_says_what_left_to_spend_today_covers_as_the_pages_do(self):
        self.assertIn(todayview.LEFT_TODAY_COVERS, _text(GUIDES / "words.md"))

    def test_the_guides_about_today_and_the_budget_link_to_it(self):
        for name in ("today", "budget", "money-map", "lenses", "concepts"):
            self.assertIn("](words.md)", (GUIDES / f"{name}.md").read_text(),
                          name)
        self.assertIn("](guides/words.md)", (ROOT / "docs/faq.md").read_text())


class NoGuideTeachesARetiredWord(unittest.TestCase):
    def test_the_guides_the_faq_and_the_readme(self):
        docs = sorted(GUIDES.glob("*.md")) + [
            ROOT / "docs" / "faq.md", ROOT / "docs" / "quickstart.md",
            ROOT / "README.md"]
        for path in docs:
            text = _text(path)
            for old in RETIRED:
                self.assertNotIn(old, text, f"{path.name}: {old}")

    def test_spending_is_not_pace_where_a_guide_quotes_the_page(self):
        for name in ("today", "money-map", "budget", "lenses"):
            text = _text(GUIDES / f"{name}.md")
            self.assertIsNone(
                re.search(r"\$\w+ (over|under) pace|pace tick", text), name)


if __name__ == "__main__":
    unittest.main()
