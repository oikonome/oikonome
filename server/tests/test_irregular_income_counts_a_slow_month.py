"""Irregular income counts a slow month (specs/today-figures.md,
"Irregular income counts a slow month"): income deposits into the walked
checking account that no paycheck series claims, from payers who paid in
most recent weeks and lately, are walked at the 20th percentile of their
28-day totals over the last 16 weeks (forecast.irregular_income) — a
month-long window, never a weekly one — as the walk's own weekly events,
and said in one server sentence (todayview.counted_note). Nothing for a
salaried household's odd deposit or a one-off refund. Figures and names
are invented."""

import datetime as dt
import unittest

from oikonome.engine import budget, forecast, forecast_score
from oikonome.web import report, todayview

from .util import TODAY, add_bill, add_txn, make_db, write_config

D = dt.date
LABEL = "Irregular income (at its slow pace)"
# the Mondays and Thursdays of the 16 weeks to yesterday (07/14/26)
MONDAYS = [D(2026, 7, 13) - dt.timedelta(days=7 * i) for i in range(16)]
THURSDAYS = [D(2026, 7, 9) - dt.timedelta(days=7 * i) for i in range(16)]


def _pay(conn, day, amount, name):
    add_txn(conn, day, -amount, name, account="chk", primary="INCOME",
            detailed="INCOME_OTHER_INCOME")


class _Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        forecast.forget_learned()

    def tearDown(self):
        self.conn.close()

    def build(self):
        forecast.forget_learned()
        return forecast.build(self.conn, today=TODAY, days=60)

    def walked(self, f=None):
        f = f or self.build()
        return [(d, a) for d, a, p in f["events"] if p == LABEL]

    def note(self):
        st = report.gather(self.conn, TODAY)
        return st, todayview.build_context(st)["counted_note"]


class SlowMonth(_Base):
    def gig(self):
        # sizes that alternate week to week: four weeks always bring the
        # same, and neither payer has a salary's shape
        for k, d in enumerate(MONDAYS):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0,
                 "PEBBLEBROOK DELIVERIES PAYOUT")
        for k, d in enumerate(THURSDAYS):
            _pay(self.conn, d, 100.0 if k % 2 else 200.0, "CORVID TUTORING")

    def test_a_steady_four_weeks_is_walked_each_week_and_said(self):
        self.gig()
        f = self.build()
        got = self.walked(f)
        self.assertEqual(got[:2], [("2026-07-22", 450.0),
                                   ("2026-07-29", 450.0)])
        self.assertEqual(len(got), 9)
        # the last four days of the horizon, at the same pace
        self.assertEqual(got[-1], ("2026-09-13", round(1800 / 28 * 4, 2)))
        st, note = self.note()
        want = ("This forecast counts your irregular income from Corvid "
                "Tutoring and Pebblebrook Deliveries Payout at its slow "
                "pace: about $1,800 every four weeks, where a usual four "
                "weeks has brought about $1,800.")
        self.assertEqual(note, want)
        _s, plain, html = report.build(st)
        self.assertIn(want, plain)
        self.assertIn(want, html)

    def test_a_payer_is_named_without_the_bank_lines_numbers_or_person(self):
        # a feed row with no merchant: the bank's line carries an account
        # number, a reference field and the person paid
        line = ("PEBBLEBROOK DELIVERIES PAYOUT ACCT 006612904417 "
                "REF:5D8Q20 INDN:MARLOW TEASDALE CO ID:7730158246")
        for k, d in enumerate(MONDAYS):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0, line)
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name = %s", (line,))
        f = self.build()
        self.assertTrue(f["irregular_income"])
        st, note = self.note()
        self.assertIn("Pebblebrook Deliveries Payout", note)
        _s, plain, html = report.build(st)
        for text in (note, " ".join(f["irregular_income"]["payers"]),
                     plain, html):
            for bit in ("006612904417", "5D8Q20", "Marlow", "MARLOW",
                        "7730158246"):
                self.assertNotIn(bit, text)

    def test_the_slow_pace_is_a_month_long_window_not_a_week(self):
        # every other week dry: a weekly 20th percentile would be $0
        for k, d in enumerate(MONDAYS[::2]):
            _pay(self.conn, d, 500.0 if k % 2 else 700.0,
                 "PEBBLEBROOK DELIVERIES PAYOUT")
        f = self.build()
        rule = f["irregular_income"]
        self.assertEqual(rule["slow"], 1200.0)
        self.assertEqual(self.walked(f)[0], ("2026-07-22", 300.0))

    def test_a_slow_stretch_lowers_it(self):
        for k, d in enumerate(MONDAYS):
            _pay(self.conn, d, 100.0 if k in (4, 5, 6, 7) else 400.0,
                 "PEBBLEBROOK DELIVERIES PAYOUT")
        rule = self.build()["irregular_income"]
        self.assertLess(rule["slow"], rule["usual"])
        self.assertLessEqual(rule["slow"], 700.0)

    def test_a_payer_gone_quiet_is_not_counted(self):
        for k, d in enumerate(MONDAYS[2:]):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0,
                 "PEBBLEBROOK DELIVERIES PAYOUT")
        # its last deposit 06/29: sixteen days of quiet, past a weekly
        # payer's reach of two weeks (forecast.irregular_reach)
        self.assertEqual(self.walked(), [])
        self.assertIsNone(self.note()[1])

    def test_a_salary_shaped_payer_is_the_paycheck_detectors(self):
        # the same amount on the same weekday every week: a wage no
        # series names yet, not irregular income
        for d in MONDAYS:
            _pay(self.conn, d, 900.0, "BIRCHWOOD STAFFING PAYROLL")
        self.assertIsNone(self.build()["irregular_income"])

    def test_wages_that_stopped_are_not_walked(self):
        for d in MONDAYS[2:]:
            _pay(self.conn, d, 900.0, "BIRCHWOOD STAFFING PAYROLL")
        self.assertIsNone(self.build()["irregular_income"])

    def test_a_deposit_counted_elsewhere_is_not_counted_again(self):
        self.gig()
        from oikonome.engine import budget as _b
        cfg = _b.load_config(self.conn)
        claimants = _b._income_claimants(self.conn, [])
        whole = forecast.irregular_income(self.conn, "chk", TODAY, claimants)
        ids = {r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE name = 'CORVID TUTORING' "
            "ORDER BY id").fetchall()}
        part = forecast.irregular_income(self.conn, "chk", TODAY, claimants,
                                         skip=ids)
        self.assertEqual(whole["slow"], 1800.0)
        self.assertEqual(part["slow"], 1200.0)
        self.assertEqual(part["payers"], ["Pebblebrook Deliveries Payout"])
        self.assertIsNotNone(cfg)

    def test_a_deposit_dated_today_moves_nothing_learned(self):
        self.gig()
        before = self.build()["irregular_income"]
        _pay(self.conn, TODAY, 900.0, "PEBBLEBROOK DELIVERIES PAYOUT")
        kept = forecast.build(self.conn, today=TODAY,
                              days=60)["irregular_income"]
        fresh = self.build()["irregular_income"]
        self.assertEqual(kept, fresh)
        self.assertEqual(before, fresh)

    def test_it_is_recorded_as_income_of_its_own(self):
        self.gig()
        row = forecast_score.compact(self.build(), TODAY)
        kinds = {e[3] for e in row["inputs"]["events"] if e[2] == LABEL}
        self.assertEqual(kinds, {"irregular"})

    def test_a_deposit_a_paycheck_series_claims_is_not_irregular(self):
        self.gig()
        add_bill(self.conn, "Pebblebrook Deliveries Payout", 300.0,
                 frequency="WEEKLY", interval=1, next_due=D(2026, 7, 20),
                 income=True, last_seen=MONDAYS[0])
        rule = self.build()["irregular_income"]
        self.assertEqual(rule["payers"], ["Corvid Tutoring"])
        self.assertEqual(rule["slow"], 600.0)


class RenamedPaycheck(_Base):
    PAYDAYS = [D(2026, 7, 9) - dt.timedelta(days=14 * i) for i in range(9)]

    def test_a_paycheck_under_a_new_name_is_not_counted_twice(self):
        # the walked series' last six checks came under another name
        for i, d in enumerate(self.PAYDAYS):
            add_txn(self.conn, d, -2400.0 - (200 * (i % 3)),
                    "LINDENFORD PAYROLL SVC" if i < 6
                    else "ACME PAYROLL DIRECT DEP", account="chk",
                    primary="INCOME", detailed="INCOME_WAGES")
        add_bill(self.conn, "Acme Payroll", 2400.0, frequency="WEEKLY",
                 interval=2, next_due=D(2026, 7, 23), income=True,
                 last_seen=self.PAYDAYS[6])
        f = self.build()
        self.assertIsNone(f["irregular_income"])
        self.assertEqual(self.walked(f), [])


class Salaried(_Base):
    PAYDAYS = [D(2026, 7, 9) - dt.timedelta(days=14 * i) for i in range(9)]

    def salary(self):
        for d in self.PAYDAYS:
            add_txn(self.conn, d, -2400.0, "ACME PAYROLL DIRECT DEP",
                    account="chk", primary="INCOME",
                    detailed="INCOME_WAGES")
        add_bill(self.conn, "Acme Payroll", 2400.0, frequency="WEEKLY",
                 interval=2, next_due=D(2026, 7, 23), income=True,
                 last_seen=self.PAYDAYS[0])

    def test_a_small_side_income_beside_a_salary_is_not_walked(self):
        self.salary()
        for d in MONDAYS:
            _pay(self.conn, d, 40.0, "PEBBLEBROOK DELIVERIES PAYOUT")
        f = self.build()
        self.assertIsNone(f["irregular_income"])
        self.assertEqual(self.walked(f), [])

    def test_a_tax_refund_is_not_irregular_income(self):
        self.salary()
        add_txn(self.conn, D(2026, 6, 3), -2600.0, "IRS TREAS 310 TAX REF",
                account="chk", primary="INCOME",
                detailed="INCOME_TAX_REFUND")
        self.assertIsNone(self.build()["irregular_income"])

    def test_one_payers_lump_now_and_then_is_not_irregular_income(self):
        for d in MONDAYS[::5]:
            _pay(self.conn, d, 900.0, "PEBBLEBROOK DELIVERIES PAYOUT")
        self.assertIsNone(self.build()["irregular_income"])
        cfg = budget.load_config(self.conn)
        self.assertIsNotNone(cfg)



class TodaysMoney(_Base):
    def test_irregular_income_already_in_the_balance_is_not_walked_again(
            self):
        SlowMonth.gig(self)
        _pay(self.conn, TODAY, 300.0, "PEBBLEBROOK DELIVERIES PAYOUT")
        add_txn(self.conn, TODAY - dt.timedelta(days=1), -100.0,
                "CORVID TUTORING", account="chk", primary="INCOME",
                detailed="INCOME_OTHER_INCOME", pending=1)
        got = self.walked()
        # the first week's $450 less the $400 the balance already holds
        self.assertEqual(got[0], ("2026-07-22", 50.0))
        self.assertEqual(got[1], ("2026-07-29", 450.0))

    def test_a_claimed_paycheck_sharing_a_payers_lead_word_is_not_held(self):
        """A salary deposit landing today whose payer shares its first
        word with a counted irregular payer is the salary's (its series
        claims it): it is not irregular money already in the balance, so
        the irregular weeks it would cover are still walked."""
        SlowMonth.gig(self)
        paydays = [D(2026, 7, 14) - dt.timedelta(days=14 * i)
                   for i in range(1, 9)]
        for d in paydays:
            add_txn(self.conn, d, -1000.0, "PEBBLEBROOK PAYROLL",
                    account="chk", primary="INCOME",
                    detailed="INCOME_WAGES")
        add_bill(self.conn, "Pebblebrook Payroll", 1000.0,
                 frequency="WEEKLY", interval=2, next_due=TODAY,
                 income=True, last_seen=paydays[0],
                 merchant="Pebblebrook Payroll")
        before = self.walked()
        self.assertTrue(before)
        add_txn(self.conn, TODAY, -1000.0, "PEBBLEBROOK PAYROLL",
                account="chk", primary="INCOME", detailed="INCOME_WAGES")
        self.assertEqual(self.walked(), before)

    def test_two_senders_on_one_bank_form_are_one_payer_for_the_balance(self):
        """Two senders whose deposits group as one payer (one bank form)
        keep their own names, but the pace counts them together, so what
        either has put in today's balance comes off the same walk."""
        for k, d in enumerate(MONDAYS):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0,
                 "ZELLE PAYMENT FROM:WREN")
        for k, d in enumerate(THURSDAYS):
            _pay(self.conn, d, 100.0 if k % 2 else 200.0,
                 "ZELLE PAYMENT FROM:OSKAR")
        add_txn(self.conn, TODAY - dt.timedelta(days=1), -100.0,
                "ZELLE PAYMENT FROM:OSKAR", account="chk", primary="INCOME",
                detailed="INCOME_OTHER_INCOME", pending=1)
        # a bank line with no merchant: named from its own words
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name LIKE 'ZELLE%%'")
        f = self.build()
        got = self.walked(f)
        self.assertEqual(got[0], ("2026-07-22", 350.0))
        self.assertEqual(got[1], ("2026-07-29", 450.0))
        # named for the form both share, never one sender for both
        self.assertEqual(f["irregular_income"]["payers"], ["Zelle Payment"])

    def refs(self):
        """One payer whose every deposit carries its own reference number,
        so its bank lines share no form: one group by its lead word."""
        for k, d in enumerate(sorted(MONDAYS + THURSDAYS)):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0,
                 f"MOBILE DEPOSIT REF {52640000 + 41 * k}")
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name LIKE 'MOBILE%%'")

    def test_one_payer_under_many_reference_numbers_is_said_once(self):
        self.refs()
        f = self.build()
        # every name is kept for matching
        self.assertEqual(len(f["irregular_income"]["payers"]), 32)
        _st, note = self.note()
        self.assertEqual(
            note, "This forecast counts your irregular income from Mobile "
                  "Deposit Ref at its slow pace: about $2,400 every four "
                  "weeks, where a usual four weeks has brought about "
                  "$2,400.")

    def test_a_deposit_under_a_new_reference_number_is_in_the_balance(self):
        """A pending deposit of the counted payer under a reference never
        seen before is that payer's money, already in today's balance."""
        self.refs()
        add_txn(self.conn, TODAY, -300.0, "MOBILE DEPOSIT REF 52649999",
                account="chk", primary="INCOME",
                detailed="INCOME_OTHER_INCOME", pending=1)
        self.conn.execute("UPDATE transactions SET merchant_name = NULL "
                          "WHERE name LIKE 'MOBILE%%'")
        got = self.walked()
        self.assertEqual(got[0], ("2026-07-22", 300.0))
        self.assertEqual(got[1], ("2026-07-29", 600.0))


if __name__ == "__main__":
    unittest.main()
