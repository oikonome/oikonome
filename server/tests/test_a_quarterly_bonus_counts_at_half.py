"""A quarterly bonus counts at half, a few days late (specs/today-figures.md,
"A quarterly bonus counts at half, a few days late"): after three income
deposits about a quarter apart from one payer, beyond the regular
paycheck, the next is walked at half the usual size BONUS_LATE_DAYS after
its usual date, labelled as an estimate (forecast.quarterly_bonus), and
said in one server sentence (todayview.counted_note). It is dropped once
that date passes without it. Figures and names are invented."""

import datetime as dt
import unittest

from oikonome.engine import forecast, forecast_score
from oikonome.web import report, todayview

from .util import TODAY, add_bill, add_txn, make_db, write_config

D = dt.date
LABEL = "Acme Bonus (estimate, half the usual)"
PAY = "ACME PAYROLL DIRECT DEP"
BONUS = "ACME BONUS"


class _Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        forecast.forget_learned()
        # a monthly salary on the 28th, a year of it
        for k in range(13):
            y, m = (2025 + (6 + k) // 12, (6 + k) % 12 + 1)
            d = D(y, m, 28)
            if d < TODAY:
                add_txn(self.conn, d, -3300.0, PAY, account="chk",
                        primary="INCOME", detailed="INCOME_WAGES")
        add_bill(self.conn, "Acme Payroll", 3300.0,
                 next_due=D(2026, 7, 28), income=True,
                 last_seen=D(2026, 6, 28))

    def tearDown(self):
        self.conn.close()

    def bonus(self, days, amounts):
        for d, a in zip(days, amounts):
            add_txn(self.conn, d, -a, BONUS, account="chk", primary="INCOME",
                    detailed="INCOME_WAGES")

    def build(self):
        forecast.forget_learned()
        return forecast.build(self.conn, today=TODAY, days=60)

    def walked(self, f=None):
        f = f or self.build()
        return [(d, a) for d, a, p in f["events"] if p == LABEL]


class QuarterlyBonus(_Base):
    DAYS = [D(2025, 11, 18), D(2026, 2, 18), D(2026, 5, 19)]

    def test_after_three_a_quarter_apart_the_next_counts_at_half(self):
        self.bonus(self.DAYS, [3000.0, 4400.0, 3600.0])
        f = self.build()
        # usual date 08/18 (the gaps' median, 91 days); five days late
        self.assertEqual(self.walked(f), [("2026-08-23", 1800.0)])
        self.assertIn(LABEL, f["estimated"])
        st = report.gather(self.conn, TODAY)
        want = ("This forecast expects about $1,800 from Acme Bonus on "
                "08/23/26: half its usual size and a few days after it "
                "usually lands, since a bonus can come late, smaller or not "
                "at all.")
        self.assertEqual(todayview.build_context(st)["counted_note"], want)
        _s, plain, html = report.build(st)
        self.assertIn(want, plain)
        self.assertIn(want, html)

    def test_two_arrivals_are_not_enough(self):
        self.bonus(self.DAYS[1:], [4400.0, 3600.0])
        self.assertEqual(self.walked(), [])

    def test_lumps_not_a_quarter_apart_are_not_a_bonus(self):
        self.bonus([D(2026, 1, 20), D(2026, 3, 3), D(2026, 5, 19)],
                   [3000.0, 4400.0, 3600.0])
        self.assertEqual(self.walked(), [])

    def test_a_date_passed_without_it_drops_it(self):
        self.bonus([D(2025, 7, 15), D(2025, 10, 14), D(2026, 1, 13)],
                   [3000.0, 4400.0, 3600.0])
        # expected 04/14/26 (+5): passed with nothing
        f = self.build()
        self.assertEqual(self.walked(f), [])
        self.assertIsNone(f["quarterly_bonus"])

    def test_a_paycheck_under_another_name_is_never_a_bonus(self):
        # a quarterly series whose checks come under a new name, of its
        # size, on its paydays: they continue the series
        add_bill(self.conn, "Acme Retainer", 2500.0, frequency="MONTHLY",
                 interval=3, next_due=D(2026, 8, 18), income=True,
                 last_seen=D(2025, 8, 18))
        self.bonus(self.DAYS, [2500.0, 2600.0, 2450.0])
        self.conn.execute("UPDATE transactions SET name = 'LINDENFORD "
                          "RETAINER', merchant_name = 'LINDENFORD RETAINER' "
                          "WHERE name = %s", (BONUS,))
        self.assertIsNone(self.build()["quarterly_bonus"])

    def test_the_regular_paycheck_is_never_a_bonus(self):
        f = self.build()
        self.assertIsNone(f["quarterly_bonus"])

    def test_a_deposit_dated_today_moves_nothing_learned(self):
        from oikonome.engine import budget
        self.bonus(self.DAYS, [3000.0, 4400.0, 3600.0])
        claimants = budget._income_claimants(self.conn, [])
        before = forecast.quarterly_bonus(self.conn, "chk", TODAY, claimants)
        self.build()
        add_txn(self.conn, TODAY, -5000.0, BONUS, account="chk",
                primary="INCOME", detailed="INCOME_WAGES")
        cfg = budget.load_config(self.conn)
        # the key: the income series, then the stopped ones (none)
        kept = forecast.learned(self.conn, cfg, TODAY, "bonus:chk:"
                                + "|".join(sorted(str(b["payee"])
                                                  for b in claimants))
                                + ":",
                                lambda: None)
        fresh = forecast.quarterly_bonus(self.conn, "chk", TODAY, claimants)
        self.assertEqual(kept, fresh)
        self.assertEqual(before, fresh)
        # ...and the walk does not count it twice: it is in the balance
        self.assertEqual(self.walked(), [])

    def test_it_is_recorded_as_a_bonus(self):
        self.bonus(self.DAYS, [3000.0, 4400.0, 3600.0])
        row = forecast_score.compact(self.build(), TODAY)
        self.assertEqual({e[3] for e in row["inputs"]["events"]
                          if e[2] == LABEL}, {"bonus"})



class ArrivedOrMissed(_Base):
    """Expected 07/14/26 (+5: walked 07/19/26) from three arrivals."""
    DAYS = [D(2025, 10, 14), D(2026, 1, 13), D(2026, 4, 14)]

    def setUp(self):
        super().setUp()
        self.bonus(self.DAYS, [3600.0, 3600.0, 3600.0])

    def test_it_is_walked_before_it_lands(self):
        self.assertEqual(self.walked(), [("2026-07-19", 1800.0)])

    def test_a_bonus_posted_today_is_not_walked_again(self):
        add_txn(self.conn, TODAY, -3600.0, BONUS, account="chk",
                primary="INCOME", detailed="INCOME_WAGES")
        f = self.build()
        self.assertEqual(self.walked(f), [])
        self.assertIsNone(f["quarterly_bonus"])

    def test_a_pending_bonus_is_not_walked_again(self):
        add_txn(self.conn, TODAY - dt.timedelta(days=1), -3600.0, BONUS,
                account="chk", primary="INCOME", detailed="INCOME_WAGES",
                pending=1)
        self.assertEqual(self.walked(), [])

    def test_a_pending_bonus_from_the_other_sender_is_not_walked_again(self):
        """Two senders on one bank form are one bonus payer: the bonus is
        named for the form they share, and either one's pending deposit is
        the bonus landing."""
        self.conn.execute("DELETE FROM transactions WHERE name = %s",
                          (BONUS,))
        for d, who in zip(self.DAYS, ("WREN", "OSKAR", "WREN")):
            add_txn(self.conn, d, -3600.0, f"ZELLE PAYMENT FROM:{who}",
                    account="chk", primary="INCOME", detailed="INCOME_WAGES")
        # a bank line with no merchant: named from its own words
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name LIKE 'ZELLE%%'")
        label = "Zelle Payment (estimate, half the usual)"
        f = self.build()
        self.assertEqual(
            [p for _d, _a, p in f["events"] if "half the usual" in p], [label])
        add_txn(self.conn, TODAY - dt.timedelta(days=1), -3600.0,
                "ZELLE PAYMENT FROM:OSKAR", account="chk", primary="INCOME",
                detailed="INCOME_WAGES", pending=1)
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name LIKE 'ZELLE%%'")
        f = self.build()
        self.assertEqual(
            [p for _d, _a, p in f["events"] if "half the usual" in p], [])

    def test_the_drill_names_the_bonus_on_its_own(self):
        from oikonome.engine import forecast_score as fs
        self.conn.execute("UPDATE accounts SET updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.assertTrue(fs.record(self.conn, TODAY))
        later = TODAY + dt.timedelta(days=7)
        add_txn(self.conn, later - dt.timedelta(days=2), 40.0, "CORNER CAFE",
                account="chk", primary="FOOD_AND_DRINK")
        self.conn.execute("UPDATE accounts SET balance_available = 4960, "
                          "balance_current = 4960, updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.conn._memo = None
        self.assertTrue(fs.record(self.conn, later))
        out = fs.miss(self.conn, later, 7, later + dt.timedelta(days=1))
        self.assertIsNotNone(out)
        kinds = {p["kind"]: p for p in out["parts"]}
        self.assertEqual(kinds["bonus"]["predicted"], 1800.0)
        self.assertEqual(kinds["bonus"]["actual"], 0.0)
        self.assertEqual(kinds["bonus"]["label"], "Bonus")
        self.assertEqual(round(sum(p["diff"] for p in out["parts"]) * 100),
                         round(out["error"] * 100))


class ABankLineWithFields(_Base):
    """A bonus deposit with no merchant, whose bank line carries an
    account number and fields: the drill counts it as the bonus landing,
    under the name the night kept or the whole line a night kept before
    payers were named without those fields."""
    DAYS = [D(2025, 10, 14), D(2026, 1, 13), D(2026, 4, 14)]
    LINE = "ACME BONUS ACCT 000000000042 REF:7K2M41 INDN:JANE SAMPLE"

    def setUp(self):
        super().setUp()
        for d in self.DAYS:
            add_txn(self.conn, d, -5200.0, self.LINE, account="chk",
                    primary="INCOME", detailed="INCOME_WAGES")
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name = %s", (self.LINE,))

    def drill(self, legacy=False):
        fs = forecast_score
        self.conn.execute("UPDATE accounts SET updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.assertTrue(fs.record(self.conn, TODAY))
        if legacy:
            # the night as it was kept before: the whole line, title-cased
            self.conn.execute(
                "UPDATE forecast_nights SET inputs = replace(inputs::text, "
                "%s, %s)::jsonb WHERE as_of = %s",
                ("Acme Bonus Acct …0042", self.LINE.title(), TODAY))
            self.assertIn(self.LINE.title(), self.conn.execute(
                "SELECT inputs::text AS t FROM forecast_nights "
                "WHERE as_of = %s", (TODAY,)).fetchone()["t"])
        later = TODAY + dt.timedelta(days=7)
        add_txn(self.conn, later - dt.timedelta(days=2), -5200.0, self.LINE,
                account="chk", primary="INCOME", detailed="INCOME_WAGES",
                txn_id="bonus-lands")
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE id = 'bonus-lands'")
        self.conn.execute("UPDATE accounts SET balance_available = 10200, "
                          "balance_current = 10200, updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.conn._memo = None
        self.assertTrue(fs.record(self.conn, later))
        out = fs.miss(self.conn, later, 7, later + dt.timedelta(days=1))
        self.assertIsNotNone(out)
        kinds = {p["kind"]: p for p in out["parts"]}
        self.assertEqual(kinds["bonus"]["actual"], 5200.0)
        self.assertEqual(round(sum(p["diff"] for p in out["parts"]) * 100),
                         round(out["error"] * 100))

    def test_the_drill_counts_it_as_the_bonus_landing(self):
        self.drill()

    def test_a_night_kept_under_the_whole_line_still_matches_it(self):
        self.drill(legacy=True)


class MissedBonus(_Base):
    # expected 07/04/26, walked 07/09/26: that day passed with nothing
    DAYS = [D(2025, 10, 4), D(2026, 1, 3), D(2026, 4, 4)]

    def test_a_missed_bonus_is_said_for_two_weeks(self):
        self.bonus(self.DAYS, [3600.0, 3600.0, 3600.0])
        f = self.build()
        self.assertEqual(self.walked(f), [])
        self.assertIsNone(f["quarterly_bonus"])
        st = report.gather(self.conn, TODAY)
        want = ("The bonus this forecast expected from Acme Bonus "
                "around 07/04/26 has not arrived; it is no longer counted.")
        self.assertEqual(todayview.build_context(st)["counted_note"], want)

    def test_after_two_weeks_it_is_not_said(self):
        self.bonus([d - dt.timedelta(days=10) for d in self.DAYS],
                   [3600.0, 3600.0, 3600.0])
        st = report.gather(self.conn, TODAY)
        self.assertIsNone(todayview.build_context(st)["counted_note"])


if __name__ == "__main__":
    unittest.main()
