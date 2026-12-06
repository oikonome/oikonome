"""A grouped paycheck row's answer is stored on the descriptions it showed
(specs/w2-wages.md, "Fold answers are stored on their members").

A payer and account whose descriptions keep changing are one row, and the
row's key is built from the display payer, which a rename changes. So the
answer given on the row is written as the same answer on each member the
view listed, whose keys do not move, and a rename leaves it counting.
"""
import unittest

from oikonome.engine import budget, merchant_dedup, paychecks

from .test_a_paycheck_answer_covers_the_deposits_it_was_given_for import (
    STABLE, _Fold, _own, _variant)
from .test_this_years_paychecks_close_the_wage_base import PAYER, TODAY


class AGroupedAnswerRestsOnItsMembersTests(_Fold):
    def _stored(self):
        """Each stream with the answer that covers it."""
        return paychecks.resolved(
            paychecks.ss_stored(budget.load_config(self.conn)),
            paychecks.series_members(self.conn, 2026, TODAY))

    def test_a_grouped_answer_survives_renaming_the_payer(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        self.assertEqual(self._got("spouse")["total"], 168_000.0)
        merchant_dedup.rename(self.conn, PAYER, "Invented Payroll Group")
        (s,) = self._series()
        self.assertEqual((s["name"], s["answer"]),
                         ("Invented Payroll Group", "spouse"))
        self.assertEqual(self._got("spouse")["total"], 168_000.0)

    def test_the_answer_is_written_on_each_member_the_view_showed(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        shown = s["members"][:3]
        self._answer_row(s["key"], "spouse", shown=frozenset(shown))
        self.assertEqual(self._stored(), {m: "spouse" for m in shown})

    def test_count_them_too_adds_only_the_members_it_posts(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        first = s["members"][:2]
        self._answer_row(s["key"], "spouse", shown=frozenset(first))
        (s,) = self._series()
        more = [m for m in s["members"] if m not in first][:1]
        self._answer_row(s["key"], "spouse", shown=frozenset(more))
        self.assertEqual(self._stored(),
                         {m: "spouse" for m in first + more})

    def test_a_different_answer_forgets_what_the_view_did_not_show(self):
        """The row was the spouse's across every line; answered as the
        primary earner's from a view of two lines, it holds the new
        answer on those two and the other lines wait to be asked."""
        self._stable()
        self._variants(5)
        (s,) = self._series()
        self._answer_row(s["key"], "spouse",
                         shown=frozenset(s["members"]))
        two = s["members"][:2]
        self._answer_row(s["key"], "primary", shown=frozenset(two))
        self.assertEqual(self._stored(), {m: "primary" for m in two})
        waiting = sum(9 if m == _own(STABLE) else 1
                      for m in s["members"] if m not in two)
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("primary", waiting))

    def test_a_different_answer_on_a_row_that_disagreed_forgets_nothing(
            self):
        """The row's lines already disagreed (one said "no"), so it had no
        answer to replace: a new answer changes only the lines its view
        showed."""
        self._stable()
        self._variants(5)
        (s,) = self._series()
        odd = _own(_variant(STABLE, 4))
        rest = [m for m in s["members"] if m != odd]
        self._answer_row(s["key"], "spouse", shown=frozenset(rest))
        self._answer(odd, "no")
        self._answer_row(s["key"], "primary", shown=frozenset(rest[:1]))
        self.assertEqual(self._stored(), {
            rest[0]: "primary", **{m: "spouse" for m in rest[1:]},
            odd: "no"})

    def test_an_old_grouped_answer_on_the_first_keying_still_reads(self):
        """A fold answered by an earlier build, stored as {answer,
        covers} on the first keying's fold key: its members count."""
        self._stable()
        self._variants(5)
        words = paychecks.series_words
        old = paychecks.series_key
        fold = old(PAYER, "chk", "*")
        covers = [old(PAYER, "chk", words(STABLE))] + [
            old(PAYER, "chk", words(_variant(STABLE, i))) for i in range(5)]
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = {fold: {"answer": "spouse",
                                            "covers": covers}}
        (s,) = self._series()
        self.assertEqual((s["answer"], s["uncovered"]), ("spouse", 0))
        self.assertEqual(self._got("spouse")["total"], 168_000.0)
        # answered again from the current list, it rests on the members
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        self.assertEqual(self._stored(),
                         {m: "spouse" for m in s["members"]})
        self.assertEqual(self._got("spouse")["total"], 168_000.0)

    def test_a_forget_on_the_row_forgets_every_member(self):
        self._stable()
        self._variants(5)
        (s,) = self._series()
        self._answer_row(s["key"], "spouse", shown=frozenset(s["members"]))
        self._answer_row(s["key"], None)
        self.assertEqual(self._stored(), {})
        self.assertIsNone(self._series()[0]["answer"])


if __name__ == "__main__":
    unittest.main()
