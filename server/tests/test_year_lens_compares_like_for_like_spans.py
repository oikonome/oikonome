"""The Year lens sets the lens year against the SAME span of the year
before. While the year is in progress the prior year is cut at the same
day of the year (Feb 29 reads as Feb 28; a month's last day takes the
prior year's whole month), so a household whose spending did not change
reads a zero delta — never a green drop every category shows only because
eleven months are set against twelve. A closed year compares whole years.
The categories, the top-line totals and `prev_through` all follow the one
window."""

import datetime as dt
import unittest

from oikonome.web import lenses

from .util import add_txn, make_db, write_config


def steady_household(conn, years):
    """$4,200 paid in on the 1st and $730 of groceries on the 5th of every
    month of `years` (invented figures)."""
    for y in years:
        for m in range(1, 13):
            add_txn(conn, dt.date(y, m, 1), -4200.0, "PAYROLL",
                    account="chk", primary="INCOME")
            add_txn(conn, dt.date(y, m, 5), 730.0, "GROCER",
                    primary="FOOD_AND_DRINK")


class PriorYearWindowTests(unittest.TestCase):
    def test_year_in_progress_stops_at_the_same_day(self):
        self.assertEqual(lenses.prior_year_window(2026, dt.date(2026, 11, 7)),
                         (dt.date(2025, 1, 1), dt.date(2025, 11, 8),
                          dt.date(2025, 11, 7)))

    def test_closed_year_is_whole(self):
        self.assertEqual(lenses.prior_year_window(2025, dt.date(2026, 11, 7)),
                         (dt.date(2024, 1, 1), dt.date(2025, 1, 1), None))

    def test_year_end_day_is_whole(self):
        self.assertEqual(lenses.prior_year_window(2026, dt.date(2026, 12, 31)),
                         (dt.date(2025, 1, 1), dt.date(2026, 1, 1), None))

    def test_feb_29_clamps_to_feb_28(self):
        self.assertEqual(lenses.prior_year_window(2028, dt.date(2028, 2, 29)),
                         (dt.date(2027, 1, 1), dt.date(2027, 3, 1),
                          dt.date(2027, 2, 28)))

    def test_feb_28_month_end_takes_the_leap_years_whole_february(self):
        self.assertEqual(lenses.prior_year_window(2029, dt.date(2029, 2, 28)),
                         (dt.date(2028, 1, 1), dt.date(2028, 3, 1),
                          dt.date(2028, 2, 29)))


class YearLensSpanTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=900, other_monthly=600)

    def tearDown(self):
        self.conn.close()

    def test_steady_spend_mid_november_reads_no_change(self):
        steady_household(self.conn, (2025,))
        for m in range(1, 12):        # 2026 so far: Jan .. Nov 7
            add_txn(self.conn, dt.date(2026, m, 1), -4200.0, "PAYROLL",
                    account="chk", primary="INCOME")
            add_txn(self.conn, dt.date(2026, m, 5), 730.0, "GROCER",
                    primary="FOOD_AND_DRINK")
        y = lenses.year_summary(self.conn, 2026, today=dt.date(2026, 11, 7))
        (label, cur, prev, _key), = y["categories"]
        self.assertEqual((cur, prev), (730.0 * 11, 730.0 * 11))
        self.assertEqual(y["totals"]["spend"], y["prev_totals"]["spend"])
        self.assertEqual(y["prev_totals"]["spend"], 730.0 * 11)
        self.assertEqual(y["prev_totals"]["income"], 4200.0 * 11)
        self.assertEqual(y["prev_through"], "2025-11-07")

    def test_closed_year_compares_whole_years(self):
        steady_household(self.conn, (2024, 2025))
        y = lenses.year_summary(self.conn, 2025, today=dt.date(2026, 11, 7))
        (_l, cur, prev, _k), = y["categories"]
        self.assertEqual((cur, prev), (730.0 * 12, 730.0 * 12))
        self.assertEqual(y["prev_totals"]["spend"], 730.0 * 12)
        self.assertEqual(y["prev_totals"]["income"], 4200.0 * 12)
        self.assertIsNone(y["prev_through"])

    def test_leap_day_counts_the_prior_feb_28_and_nothing_after(self):
        add_txn(self.conn, dt.date(2027, 2, 28), 410.0, "GROCER",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, dt.date(2027, 3, 1), 999.0, "GROCER",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, dt.date(2028, 2, 10), 300.0, "GROCER",
                primary="FOOD_AND_DRINK")
        y = lenses.year_summary(self.conn, 2028, today=dt.date(2028, 2, 29))
        self.assertEqual(y["categories"][0][2], 410.0)
        self.assertEqual(y["prev_totals"]["spend"], 410.0)
        self.assertEqual(y["prev_through"], "2027-02-28")


SPEND_KINDS = ("FOOD_AND_DRINK", "GENERAL_SERVICES", "GENERAL_MERCHANDISE",
               "RENT_AND_UTILITIES", "MEDICAL", "ENTERTAINMENT",
               "TRANSPORTATION", "HOME_IMPROVEMENT", "BANK_FEES",
               "PERSONAL_CARE", "TRAVEL", "GOVERNMENT_AND_NON_PROFIT",
               "EDUCATION", "OTHER")


class TheCategoriesPastTheTableTests(unittest.TestCase):
    """The table lists the year's largest categories; the rest are one
    row the server sends, so the rows the page prints add up to the
    total spend beneath them."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=900, other_monthly=600)

    def tearDown(self):
        self.conn.close()

    def test_the_rest_of_the_categories_are_one_row(self):
        # a distinct amount per category (invented), largest first
        for n, kind in enumerate(SPEND_KINDS):
            add_txn(self.conn, dt.date(2026, 3, 4), 900.0 - 40 * n,
                    f"SHOP {n}", primary=kind)
            add_txn(self.conn, dt.date(2025, 3, 4), 520.0 - 20 * n,
                    f"SHOP {n}", primary=kind)
        y = lenses.year_summary(self.conn, 2026, today=dt.date(2026, 11, 7))
        shown = y["categories"]
        self.assertEqual(len(shown), 12)
        other = y["other_categories"]
        self.assertEqual(other["label"], "Other categories")
        self.assertEqual(other["count"], len(SPEND_KINDS) - 12)
        self.assertEqual(other["amount"], 900.0 - 40 * 12 + 900.0 - 40 * 13)
        self.assertEqual(other["prev"], 520.0 - 20 * 12 + 520.0 - 20 * 13)
        self.assertEqual(round(sum(c[1] for c in shown) + other["amount"], 2),
                         y["totals"]["spend"])
        self.assertEqual(other["change"],
                         lenses.reporting.change(other["amount"],
                                                 other["prev"]))

    def test_last_years_categories_past_the_table_are_in_its_other_row(self):
        # this year fits the table; last year also spent in a category
        # this year has none of, and its column must still add up
        add_txn(self.conn, dt.date(2026, 3, 4), 430.0, "SHOP A",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, dt.date(2025, 3, 4), 310.0, "SHOP A",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, dt.date(2025, 3, 9), 170.0, "SHOP B",
                primary="TRAVEL")
        y = lenses.year_summary(self.conn, 2026, today=dt.date(2026, 11, 7))
        other = y["other_categories"]
        self.assertIsNotNone(other)
        self.assertEqual((other["amount"], other["prev"]), (0.0, 170.0))
        self.assertEqual(sum(c[2] for c in y["categories"]) + other["prev"],
                         y["prev_totals"]["spend"])

    def test_twelve_categories_with_odd_cents_have_no_other_row(self):
        # every category is listed: rounding each row on its own is no
        # reason for a row of nothing
        for n, kind in enumerate(SPEND_KINDS[:12]):
            add_txn(self.conn, dt.date(2026, 3, 4), 300.37 + n,
                    f"SHOP {n}", primary=kind)
            add_txn(self.conn, dt.date(2025, 3, 4), 210.49 + n,
                    f"SHOP {n}", primary=kind)
        y = lenses.year_summary(self.conn, 2026, today=dt.date(2026, 11, 7))
        self.assertEqual(len(y["categories"]), 12)
        self.assertIsNone(y["other_categories"])

    def test_the_other_row_is_the_real_sum_of_the_categories_past_it(self):
        for n, kind in enumerate(SPEND_KINDS[:13]):
            add_txn(self.conn, dt.date(2026, 3, 4), 300.37 + 10 * (12 - n),
                    f"SHOP {n}", primary=kind)
        y = lenses.year_summary(self.conn, 2026, today=dt.date(2026, 11, 7))
        other = y["other_categories"]
        self.assertEqual((other["count"], other["amount"], other["prev"]),
                         (1, 300.37, 0.0))

    def test_a_year_that_fits_the_table_has_no_other_row(self):
        steady_household(self.conn, (2025,))
        y = lenses.year_summary(self.conn, 2025, today=dt.date(2026, 11, 7))
        self.assertIsNone(y["other_categories"])


if __name__ == "__main__":
    unittest.main()
