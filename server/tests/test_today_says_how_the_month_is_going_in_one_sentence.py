"""Today's hero says how the month is going in ONE sentence, written once
on the server (todayview.headline) and printed by the page, the phone and
the HTML daily mail. Before it, three lines composed in three places said
the verdict, the pace and the month's remainder; a reader had to add them
up. The sentence is built only from figures the reply already carries, and
every field it draws on is still sent, so a client from before it reads
what it always read (specs/today-layout.md). Figures are invented."""

import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.web import report, todayview

from .util import _ensure_db, add_txn, seed_accounts, write_config


def _st(verdict="ON BUDGET", *, variance=0.0, remaining=340.0, budget=900.0,
        day=22, one=None):
    """The fields of a month status the sentence reads (a 30-day month)."""
    return {"verdict": verdict, "variance": variance,
            "month_remaining_paced": remaining,
            "variable_budget_paced": budget, "days_in_month": 30,
            "today": dt.date(2026, 6, day), "one_number": one}


def _one(state="ok", headline="$410 of $1,300 left this month"):
    return {"state": state, "headline": headline, "allowed": 1300}


class HeadlineSentence(unittest.TestCase):
    def test_today_says_how_the_month_is_going_in_one_sentence(self):
        cases = [
            # over pace, the month still has money
            (_st("OVER BUDGET", variance=62.4),
             "Over plan so far — $62 more than planned by today; $340 of this "
             "month's $900 left, 9 days to go.", "over"),
            (_st("UNDER BUDGET", variance=-118.0),
             "Under plan so far — $118 less than planned by today; $340 of this "
             "month's $900 left, 9 days to go.", "under"),
            # never "right on plan": on budget is a band, not a point
            (_st("ON BUDGET", variance=12.0),
             "On plan — $340 of this month's $900 left, 9 days to go.", "on"),
            # nothing left to the dollar still reads as left, not as over
            (_st("ON BUDGET", remaining=0.0),
             "On plan — $0 of this month's $900 left, 9 days to go.", "on"),
        ]
        for st, text, tone in cases:
            self.assertEqual(todayview.headline(st),
                             {"text": text, "tone": tone})

    def test_a_spent_month_is_over_whatever_the_day_says(self):
        """The month's budget gone is the news even on a day the pace
        verdict still reads on budget."""
        got = todayview.headline(_st("ON BUDGET", remaining=-45.2))
        self.assertEqual(got, {
            "text": "Over budget — this month's $900 is spent and $45 "
                    "more, 9 days to go.", "tone": "over"})
        # a remainder below zero that prints as $0 never says "$0 more"
        got = todayview.headline(_st("OVER BUDGET", variance=80.0,
                                     remaining=-0.3))
        self.assertEqual(got, {
            "text": "Over budget — this month's $900 is spent, 9 days "
                    "to go.", "tone": "over"})

    def test_the_days_left_count_today(self):
        two = todayview.headline(_st(day=29))["text"]
        self.assertTrue(two.endswith(", 2 days to go."), two)
        last = todayview.headline(_st(day=30))["text"]
        self.assertTrue(last.endswith(", last day of the month."), last)
        self.assertNotIn("to go", last)

    def test_a_past_day_is_told_in_the_past_and_dated(self):
        """A past day names its date once, with its year (the day on view
        may be in any year), speaks of "the month" (which need not be this
        one) and never counts days to go."""
        tail = "; $340 of the month's $900 was left."
        cases = [
            (_st("OVER BUDGET", variance=62.0, day=8),
             "Over plan — $62 more than planned by 06/08/26" + tail, "over"),
            (_st("UNDER BUDGET", variance=-118.0, day=8),
             "Under plan — $118 less than planned by 06/08/26" + tail,
             "under"),
            (_st("ON BUDGET", variance=12.0, day=8),
             "On plan by 06/08/26" + tail, "on"),
            (_st("ON BUDGET", remaining=-45.0, day=8),
             "Over budget — by 06/08/26 the month's $900 was spent, and $45 "
             "more.", "over"),
            # a remainder below zero that prints as $0 says no "$0 more"
            (_st("OVER BUDGET", variance=80.0, remaining=-0.3, day=8),
             "Over budget — by 06/08/26 the month's $900 was spent.", "over"),
        ]
        for st, text, tone in cases:
            got = todayview.headline(st, is_today=False)
            self.assertEqual(got, {"text": text, "tone": tone})
            for never in ("today", "to go", "this month", "so far",
                          "last day"):
                self.assertNotIn(never, got["text"])
            self.assertEqual(got["text"].count("06/08/26"), 1, got["text"])

    def test_a_past_days_date_carries_its_year(self):
        """The same day of two different years must not read alike: the
        sentence writes its date the way every other date is written."""
        st = _st("OVER BUDGET", variance=62.0, day=8)
        last_year = dict(st, today=dt.date(2025, 6, 8))
        now = todayview.headline(st, is_today=False)["text"]
        then = todayview.headline(last_year, is_today=False)["text"]
        self.assertIn("by 06/08/26;", now)
        self.assertIn("by 06/08/25;", then)
        self.assertNotEqual(now, then)
        self.assertIn(todayview.fmt_date(dt.date(2025, 6, 8)), then)

    def test_a_one_number_household_keeps_its_own_sentence(self):
        got = todayview.headline(_st("ON BUDGET", one=_one()))
        self.assertEqual(got, {"text": "$410 of $1,300 left this month",
                               "tone": "on"})
        over = todayview.headline(_st(
            "OVER BUDGET", one=_one("over", "Over by $75 this month")))
        self.assertEqual(over, {"text": "Over by $75 this month",
                                "tone": "over"})

    def test_a_one_number_month_that_is_over_is_never_coloured_calm(self):
        """The block's own state decides: a sentence that says "Over by"
        or "Nothing left" is the over colour even on a day the pace
        verdict reads on or under budget."""
        for state, words in (("over", "Over by $75 this month"),
                             ("no_room", "Nothing left this month"),
                             ("no_room", "Over by $20 this month")):
            for verdict in ("ON BUDGET", "UNDER BUDGET", "OVER BUDGET"):
                got = todayview.headline(_st(verdict,
                                             one=_one(state, words)))
                self.assertEqual(got, {"text": words, "tone": "over"},
                                 (state, verdict))
        # a month with room keeps the verdict's colour
        self.assertEqual(todayview.headline(
            _st("UNDER BUDGET", one=_one()))["tone"], "under")

    def test_a_one_number_household_on_a_past_day(self):
        """A past day prints the block's sentence for that day, as the
        page always did, coloured by the same rule."""
        got = todayview.headline(_st("ON BUDGET", day=8, one=_one()),
                                 is_today=False)
        self.assertEqual(got, {"text": "$410 of $1,300 left this month",
                               "tone": "on"})
        over = todayview.headline(
            _st("ON BUDGET", day=8,
                one=_one("over", "Over by $75 this month")), is_today=False)
        self.assertEqual(over, {"text": "Over by $75 this month",
                                "tone": "over"})
        self.assertIsNone(todayview.headline(
            _st(day=8, one=_one("no_income", "Add a paycheck")),
            is_today=False))

    def test_no_sentence_where_there_is_nothing_to_say(self):
        # one number with no income to start from: its own ask stays
        self.assertIsNone(todayview.headline(_st(
            one=_one("no_income", "Add a paycheck to see your number"))))
        # no budget figures: a sentence about $0 of $0 is arithmetic
        self.assertIsNone(todayview.headline(_st(budget=0.0, remaining=0.0)))
        # no verdict (a month the engine does not judge)
        self.assertIsNone(todayview.headline(_st("")))
        self.assertIsNone(todayview.headline(_st(None)))


class TheReplyAndTheMailCarryIt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web.app import app
        cls.client = TestClient(app)
        cls.client.post("/api/signup", data={
            "email": f"sentence-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn, food_monthly=900, other_monthly=300)
            today = dt.date.today()
            add_txn(conn, today.replace(day=1), 40.0, "PINE OUTFITTERS")
            # an older purchase, so a past day stays a past day on the
            # 1st too (a day before the first transaction is clamped to it)
            add_txn(conn, today - dt.timedelta(days=40), 25.0, "PINE OUTFITTERS")
        finally:
            conn.close()

    def test_the_reply_sends_the_sentence_beside_the_old_lines(self):
        d = self.client.get("/api/today/full").json()
        self.assertEqual(set(d["headline"]), {"text", "tone"})
        # the sentence leads with the verdict's own words
        lead = d["verdict_label"] + " — "
        self.assertTrue(d["headline"]["text"].startswith(lead), d["headline"])
        self.assertIn(f"this month's ${round(d['variable_budget_paced']):,}",
                      d["headline"]["text"])
        # a client from before the sentence reads what it always read
        for old in ("verdict", "pace_line", "month_words", "left_label",
                    "month_remaining_paced", "days_left"):
            self.assertIn(old, d)
        self.assertTrue(d["pace_line"])
        self.assertTrue(d["month_words"])

    def test_a_past_day_s_reply_tells_it_in_the_past(self):
        """?date= takes the past-day path: dated, no count of days to go
        and never "this month's" (the day may be in another month)."""
        day = dt.date.today() - dt.timedelta(days=1)
        d = self.client.get(f"/api/today/full?date={day.isoformat()}").json()
        text = d["headline"]["text"]
        self.assertIn(f"{day.month:02d}/{day.day:02d}", text)
        self.assertIn("the month's $", text)
        for never in ("today", "to go", "this month", "so far"):
            self.assertNotIn(never, text)
        self.assertRegex(text, r"(was left|was spent(, and \$[\d,]+ more)?)\.$")

    def test_the_html_mail_prints_the_sentence(self):
        d = self.client.get("/api/today/full").json()
        conn = tenancy.tenant_connect(self.tid)
        try:
            from oikonome.web.data import household_today
            st = report.gather(conn, household_today(conn))
            _subject, _plain, html = report.build(st)[:3]
        finally:
            conn.close()
        self.assertIn(d["headline"]["text"].replace("'", "&#39;"), html)


if __name__ == "__main__":
    unittest.main()
