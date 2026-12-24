"""A month with money left is never called over budget.

"Over budget" is said only when the month's money is gone. Before that
the words are about the plan so far ("Over plan so far", "Under plan so
far", "On plan"). One function decides the words and their tone
(todayview.verdict_words), by where they are shown, and every face reads
it: Today's sentence, the daily mail and its subject, the push and the
text message, the home-screen widget, the integrations summary, the Month
and Year pages and their mails (specs/plain-words.md).

The invariants:

- a month with money left never says "Over budget" while it is under way;
- a month whose money is gone says "Over budget", tone over, whatever the
  stored verdict reads (its tolerance can call a spent month on budget);
- a budget the app guessed is named, not judged;
- the stored `verdict` keeps its three values, and existing `tone`
  fields keep theirs.

Figures are invented."""

import datetime as dt
import unittest

from oikonome.notify import render
from oikonome.web import integrations, lens_email, lenses, report, todayview

from .util import (TODAY, add_ledger_history, add_txn, freeze_month, make_db,
                   write_config)

ENUMS = ("OVER BUDGET", "UNDER BUDGET", "ON BUDGET")


def _st(verdict="ON BUDGET", *, variance=0.0, remaining=340.0, budget=900.0,
        **more):
    """The fields of a month status the words read (a 30-day month)."""
    return {"verdict": verdict, "variance": variance,
            "month_remaining_paced": remaining,
            "variable_budget_paced": budget, "days_in_month": 30,
            "today": dt.date(2026, 6, 22), "one_number": None, **more}


def _cell(verdict, spent, of=900.0, status="final", mode="categories"):
    return {"m": 3, "status": status, "verdict": verdict,
            "variable_actual": spent, "variable_budget": of,
            "budget_mode": mode}


class TheWordsByWhereTheyAreShown(unittest.TestCase):
    def test_a_month_with_money_left_is_never_over_budget_under_way(self):
        want = {"OVER BUDGET": ("Over plan so far", "over"),
                "UNDER BUDGET": ("Under plan so far", "under"),
                "ON BUDGET": ("On plan", "on")}
        for enum in ENUMS:
            for left in (340.0, 0.0):
                w = todayview.verdict_words(_st(enum, remaining=left))
                self.assertEqual((w["label"], w["tone"]), want[enum])
                self.assertNotEqual(w["label"], "Over budget")

    def test_a_spent_month_is_over_budget_whatever_the_verdict_reads(self):
        for enum in ENUMS:
            for left in (-45.0, -0.3):
                self.assertEqual(
                    todayview.verdict_words(_st(enum, remaining=left)),
                    {"label": "Over budget", "tone": "over"})

    def test_a_finished_month_keeps_its_words_and_agrees_with_its_money(self):
        self.assertEqual(todayview.verdict_words(_cell("ON BUDGET", 860.0)),
                         {"label": "On budget", "tone": "on"})
        self.assertEqual(todayview.verdict_words(_cell("UNDER BUDGET", 500.0)),
                         {"label": "Under budget", "tone": "under"})
        self.assertEqual(todayview.verdict_words(_cell("OVER BUDGET", 990.0)),
                         {"label": "Over budget", "tone": "over"})
        # a few dollars past the budget sits inside the stored verdict's
        # tolerance: the pill agrees with the money printed beside it
        self.assertEqual(todayview.verdict_words(_cell("ON BUDGET", 905.0)),
                         {"label": "Over budget", "tone": "over"})
        # cents past it is not a dollar past it
        self.assertEqual(todayview.verdict_words(_cell("ON BUDGET", 900.4)),
                         {"label": "On budget", "tone": "on"})

    def test_a_projection_says_where_the_month_is_heading(self):
        want = {"OVER BUDGET": ("Heading over budget", "over"),
                "UNDER BUDGET": ("Heading under budget", "under"),
                "ON BUDGET": ("On course", "on")}
        for enum in ENUMS:
            w = todayview.verdict_words(_cell(enum, 300.0,
                                              status="projected"))
            self.assertEqual((w["label"], w["tone"]), want[enum])
        # already spent is not a projection any more
        self.assertEqual(
            todayview.verdict_words(_cell("ON BUDGET", 950.0,
                                          status="projected")),
            {"label": "Over budget", "tone": "over"})

    def test_one_number_is_within_or_over_and_asks_without_income(self):
        one = {"state": "ok", "headline": "$410 of $1,300 left this month"}
        self.assertEqual(
            todayview.verdict_words(_st(one_number=one)),
            {"label": "Within budget", "tone": "on"})
        for state in ("over", "no_room"):
            self.assertEqual(
                todayview.verdict_words(_st(one_number={"state": state})),
                {"label": "Over budget", "tone": "over"})
        self.assertIsNone(todayview.verdict_words(
            _st(one_number={"state": "no_income"})))
        # a Year cell carries the style, never the block: a one-number
        # current month is not read as a projection
        self.assertEqual(
            todayview.verdict_words(_cell("ON BUDGET", 300.0,
                                          status="projected",
                                          mode="one_number")),
            {"label": "Within budget", "tone": "on"})
        self.assertEqual(
            todayview.verdict_words(_cell("OVER BUDGET", 990.0,
                                          mode="one_number")),
            {"label": "Over budget", "tone": "over"})

    def test_the_scope_is_read_from_the_view_in_a_fixed_order(self):
        self.assertEqual(todayview.verdict_scope(_st()), "live")
        self.assertEqual(todayview.verdict_scope(
            {"status": "in_progress", "budget_mode": "categories"}), "live")
        self.assertEqual(todayview.verdict_scope(_cell("ON BUDGET", 1.0)),
                         "finished")
        self.assertEqual(todayview.verdict_scope(
            _cell("ON BUDGET", 1.0, status="projected")), "projected")
        for status in ("final", "projected", "in_progress"):
            self.assertEqual(todayview.verdict_scope(
                _cell("ON BUDGET", 1.0, status=status, mode="one_number")),
                "one_number")

    def test_a_starting_budget_is_named_and_not_judged(self):
        for enum in ENUMS:
            st = _st(enum, variance=62.0, remaining=340.0,
                     budget_origin="starting")
            self.assertEqual(todayview.verdict_words(st),
                             {"label": "Starting budget",
                              "tone": "neutral"})
            # the sentence's own tone keeps to its three values
            line = todayview.headline(st)
            self.assertTrue(line["text"].startswith("Starting budget — "))
            self.assertEqual(line["tone"], "on")
        # a finished month is judged on its own figures
        self.assertEqual(
            todayview.verdict_words(dict(_cell("ON BUDGET", 860.0),
                                         budget_origin="starting")),
            {"label": "On budget", "tone": "on"})

    def test_a_spent_month_is_over_budget_even_on_a_starting_budget(self):
        """Money gone outranks a guessed budget: the sentence would read
        "this month's $900 is spent" in a calm colour otherwise. The line
        under the headline still names the guess."""
        for enum in ENUMS:
            st = _st(enum, variance=62.0, remaining=-45.0,
                     budget_origin="starting")
            self.assertEqual(todayview.verdict_words(st),
                             {"label": "Over budget", "tone": "over"})
            line = todayview.headline(st)
            self.assertTrue(line["text"].startswith("Over budget — "),
                            line["text"])
            self.assertEqual(line["tone"], "over")
            self.assertTrue(render.push_daily(st).startswith("Over budget"))

    def test_a_past_days_words_drop_so_far_as_its_sentence_does(self):
        """A past day is told in the past: the label a reply sends for it
        is the one its headline leads with."""
        for enum, want in (("OVER BUDGET", "Over plan"),
                           ("UNDER BUDGET", "Under plan"),
                           ("ON BUDGET", "On plan")):
            st = _st(enum, variance=62.0 if enum == "OVER BUDGET" else -62.0)
            self.assertEqual(
                todayview.verdict_fields(st, past_day=True)["verdict_label"],
                want)
            self.assertEqual(
                todayview.verdict_words(st, past_day=True)["tone"],
                todayview.verdict_words(st)["tone"])
            line = todayview.headline(st, is_today=False)
            self.assertTrue(line["text"].startswith(want + " "),
                            line["text"])
        # today's keep it
        self.assertEqual(todayview.verdict_fields(
            _st("OVER BUDGET"))["verdict_label"], "Over plan so far")
        # and a past day whose money was gone is still Over budget
        self.assertEqual(todayview.verdict_fields(
            _st("ON BUDGET", remaining=-45.0), past_day=True)["verdict_label"],
            "Over budget")

    def test_no_words_where_there_is_no_verdict(self):
        self.assertIsNone(todayview.verdict_words({"verdict": None}))
        self.assertIsNone(todayview.verdict_words({}))
        self.assertEqual(todayview.verdict_fields({"verdict": None}),
                         {"verdict_label": None, "verdict_tone": None})

    def test_the_sentence_leads_with_the_same_words(self):
        for st in (_st("OVER BUDGET", variance=62.0),
                   _st("UNDER BUDGET", variance=-118.0), _st("ON BUDGET"),
                   _st("ON BUDGET", remaining=-45.0)):
            words = todayview.verdict_words(st)
            line = todayview.headline(st)
            self.assertTrue(line["text"].startswith(words["label"] + " — "))
            self.assertEqual(line["tone"], words["tone"])
            self.assertIn(line["tone"], ("over", "under", "on"))


class EveryFaceReadsTheSameWords(unittest.TestCase):
    """A household over its plan so far with money left, then with the
    month's money gone: the subject, the plain text, the push and the
    text message, the widget's reply and the integrations summary all say
    the words Today says."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=900, other_monthly=300)
        add_ledger_history(self.conn, TODAY)

    def tearDown(self):
        self.conn.close()

    def _faces(self):
        st = report.gather(self.conn, TODAY)
        words = todayview.verdict_words(st)
        subject, plain, html = report.build(st)[:3]
        return {"st": st, "label": words["label"], "tone": words["tone"],
                "subject": subject, "plain": plain, "html": html,
                "sms": render.short_daily(st), "push": render.push_daily(st),
                "summary": integrations.summary(self.conn, TODAY, st=st),
                "fields": todayview.verdict_fields(st)}

    def _same_words(self, f, label):
        self.assertEqual(f["label"], label)
        self.assertIn(f" {label} — ", f["subject"])
        self.assertIn(f"\n{label} — ", f["plain"])
        self.assertIn(f">{label} — ", f["html"])
        self.assertTrue(f["sms"].startswith(f"Oikonome: {label}"), f["sms"])
        self.assertTrue(f["push"].startswith(label), f["push"])
        self.assertLessEqual(len(f["push"]), 160)
        self.assertEqual(f["summary"]["verdict_label"], label)
        self.assertEqual(f["fields"]["verdict_label"], label)
        # the stored verdict keeps its three values on every reply
        self.assertIn(f["summary"]["verdict"], ENUMS)

    def test_over_the_plan_so_far_with_money_left(self):
        add_txn(self.conn, TODAY.replace(day=3), 800.0, "PINE OUTFITTERS")
        f = self._faces()
        self.assertEqual(f["st"]["verdict"], "OVER BUDGET")
        self.assertGreater(f["st"]["month_remaining_paced"], 0)
        self._same_words(f, "Over plan so far")
        self.assertTrue(f["subject"].startswith("🔴 Over plan so far — "))
        for face in ("subject", "plain", "html", "sms", "push"):
            self.assertNotIn("Over budget", f[face], face)
            self.assertNotIn("OVER budget", f[face], face)

    def test_the_months_money_gone(self):
        add_txn(self.conn, TODAY.replace(day=3), 1500.0, "PINE OUTFITTERS")
        f = self._faces()
        self.assertLess(f["st"]["month_remaining_paced"], 0)
        self._same_words(f, "Over budget")
        self.assertEqual(f["tone"], "over")
        self.assertTrue(f["subject"].startswith("🔴 Over budget — "))

    def test_on_plan_is_green_in_the_subject(self):
        add_txn(self.conn, TODAY.replace(day=3), 560.0, "PINE OUTFITTERS")
        f = self._faces()
        self.assertEqual(f["st"]["verdict"], "ON BUDGET")
        self._same_words(f, "On plan")
        self.assertTrue(f["subject"].startswith("🟢 On plan — "))

    def test_a_spent_starting_budget_says_over_budget_on_every_face(self):
        add_txn(self.conn, TODAY.replace(day=3), 5000.0, "PINE OUTFITTERS")
        st = report.gather(self.conn, TODAY)
        st["budget_origin"] = "starting"
        self.assertLess(st["month_remaining_paced"], 0)
        subject, _plain, _html = report.build(st)[:3]
        self.assertTrue(subject.startswith("🔴 Over budget — "), subject)
        self.assertTrue(render.push_daily(st).startswith("Over budget"))
        self.assertEqual(
            integrations.summary(self.conn, TODAY, st=st)["verdict_label"],
            "Over budget")

    def test_a_starting_budget_leads_the_subject_with_a_plain_mark(self):
        add_txn(self.conn, TODAY.replace(day=3), 800.0, "PINE OUTFITTERS")
        st = report.gather(self.conn, TODAY)
        st["budget_origin"] = "starting"
        subject, plain, _html = report.build(st)[:3]
        self.assertTrue(subject.startswith("⚪ Starting budget — "), subject)
        self.assertNotIn("🔴", subject)
        self.assertNotIn("more than planned", subject)
        self.assertTrue(render.push_daily(st).startswith("Starting budget"))
        self.assertEqual(
            integrations.summary(self.conn, TODAY, st=st)["verdict_label"],
            "Starting budget")


class TheYearCountsTheCellsAsTheyAreWorded(unittest.TestCase):
    """A month that ended a few dollars past its budget sits inside the
    stored verdict's tolerance. Its cell says "Over budget" beside its
    figures, and the count of months on or under budget counts the cells
    as worded — in the Year reply, both mails and the text message."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=900, other_monthly=300)
        add_ledger_history(self.conn, dt.date(2026, 4, 1))
        # May ends $25 past its budget; June ends well inside it
        add_txn(self.conn, dt.date(2026, 5, 10), 1225.0, "PINE OUTFITTERS")
        add_txn(self.conn, dt.date(2026, 6, 10), 700.0, "PINE OUTFITTERS")
        for m in (5, 6):
            freeze_month(self.conn, 2026, m)

    def tearDown(self):
        self.conn.close()

    def test_the_cell_the_month_page_and_the_counts_agree(self):
        year = lenses.year_summary(self.conn, 2026, today=TODAY,
                                   with_detail=True)
        cells = {c["m"]: c for c in year["cells"]}
        may, june, july = cells[5], cells[6], cells[7]
        # the stored verdict is untouched: inside its tolerance
        self.assertEqual(may["verdict"], "ON BUDGET")
        self.assertEqual((may["verdict_label"], may["verdict_tone"]),
                         ("Over budget", "over"))
        self.assertEqual(june["verdict"], "UNDER BUDGET")
        self.assertEqual((june["verdict_label"], june["verdict_tone"]),
                         ("Under budget", "under"))
        # every judged cell carries how it was budgeted
        for c in (may, june, july):
            self.assertEqual(c["budget_mode"], "categories")
        self.assertEqual(july["status"], "projected")
        self.assertIn(july["verdict_label"],
                      ("On course", "Heading over budget",
                       "Heading under budget"))
        # the Month page says the same of May as its cell
        month = lenses.month_summary(self.conn, 2026, 5, today=TODAY)
        self.assertEqual(month["verdict"], "ON BUDGET")
        self.assertEqual(month["verdict_label"], "Over budget")
        self.assertLess(month["remaining"], 0)
        # ...and the counts read the cells as worded: June and July keep
        # their budget, May does not
        judged = [c for c in year["cells"] if c.get("verdict")]
        kept = sum(1 for c in judged if c["verdict_tone"] != "over")
        self.assertEqual(kept, len(judged) - 1)
        ctx = lens_email.year_mail_context(year, 2026)
        self.assertEqual((ctx["kept"], ctx["judged"]), (kept, len(judged)))
        self.assertIn(f"on budget {kept} of {len(judged)} months",
                      render.short_yearly(year, 2026))

    def test_the_monthly_mail_says_the_cells_words_in_green_or_red(self):
        subject, plain, html = lens_email.build_monthly(
            self.conn, dt.date(2026, 6, 2))
        self.assertIn("May 2026 report card: over budget (", subject)
        self.assertIn("May 2026: over budget", plain)
        subject, plain, html = lens_email.build_monthly(
            self.conn, dt.date(2026, 7, 2))
        self.assertIn("June 2026 report card: under budget (", subject)
        d = lenses.month_summary(self.conn, 2026, 6, today=TODAY)
        year = lenses.year_summary(self.conn, 2026, today=TODAY)
        ctx = lens_email.month_mail_context(d, year, 2026, 6)
        self.assertEqual((ctx["verdict_text"], ctx["verdict_tone"]),
                         ("under budget", "pos"))
        # on budget is green, never the amber of a warning
        on = dict(d, verdict="ON BUDGET", remaining=40.0)
        ctx = lens_email.month_mail_context(on, year, 2026, 6)
        self.assertEqual((ctx["verdict_text"], ctx["verdict_tone"]),
                         ("on budget", "pos"))


if __name__ == "__main__":
    unittest.main()


class ThirtyCentsPastTheBudgetTests(unittest.TestCase):
    """A month a few cents past its budget is Over budget, and the text
    message says so without a figure: "by $0" would say less than
    nothing."""

    def _sms(self, rem):
        from unittest import mock
        st = {"verdict": "ON BUDGET", "variance": 0.0,
              "month_remaining_paced": rem, "reasons": []}
        over = {"label": "Over budget", "tone": "over"}
        with mock.patch.object(todayview, "verdict_words",
                               return_value=over):
            return render.short_daily(st).splitlines()[0]

    def test_a_remainder_under_fifty_cents_names_no_figure(self):
        self.assertEqual(self._sms(-0.30), "Oikonome: Over budget.")

    def test_a_whole_dollar_past_is_named(self):
        self.assertEqual(self._sms(-45.2), "Oikonome: Over budget by $45.")
