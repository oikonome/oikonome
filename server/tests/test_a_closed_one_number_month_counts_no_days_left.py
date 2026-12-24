"""A month closed on one number is read as it closed (its month-end
figures, budget.closed_month_status), so a past day of it has no days
left. The words an older phone prints after the hero's month figure
(`month_words`; a phone that knows the one-number block prints the
block's own sentences instead) never pair the month-end figure with a
count of days left from the day on view — "over this month's $2,000 ·
9 days left" for a month that is over.

A past day of a month that was never frozen is read as of that day, and
its days left are that day's, as every past day's are.

Figures are invented."""
import datetime as dt
import unittest
from unittest import mock

from oikonome.web import report, todayview

from .test_one_number_budget import TODAY, household
from .util import add_txn, freeze_month, make_db


class AClosedOneNumberMonthCountsNoDaysLeft(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def _past_day(self, spent, *, frozen=True):
        household(self.conn)
        add_txn(self.conn, dt.date(2026, 2, 6), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 2, 10), spent, "PINE OUTFITTERS")
        if frozen:
            freeze_month(self.conn, 2026, 2)
        noon = dt.datetime.combine(TODAY, dt.time(12))
        with mock.patch("oikonome.localtime.now_local", return_value=noon):
            day = report.gather(self.conn, dt.date(2026, 2, 20), live=False)
        return day, todayview.hero_face(day)["month_words"]

    def test_over_says_no_days_left(self):
        day, words = self._past_day(2600.0)
        self.assertIsNone(day["one_number"]["days_left"])
        self.assertTrue(words.startswith("over this month's $2,000"), words)
        self.assertNotIn("left ·", words)
        self.assertNotIn("days left", words)

    def test_within_says_no_days_left(self):
        day, words = self._past_day(1700.0)
        self.assertTrue(words.startswith("of $2,000 left this month"), words)
        self.assertNotIn("days left", words)

    def test_a_month_never_frozen_reads_as_of_its_day(self):
        day, words = self._past_day(1700.0, frozen=False)
        self.assertIsNotNone(day["one_number"]["days_left"])
        self.assertIn("9 days left", words)


if __name__ == "__main__":
    unittest.main()
