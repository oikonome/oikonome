"""The bank's own transfers to savings are walked and named
(specs/today-figures.md, "The bank's own transfers to savings are walked
and named"): a transfer out of the walked checking account to another
account of the household that is not a checking account, seen after most
paychecks of one series or on the first days of most months, is walked
forward (forecast.bank_sweeps) and said in one server sentence
(todayview.counted_note). It stops on the first cycle without one; a
transfer to a second checking account, or to the account of a savings
plan set up in the app, is not walked. Figures and names are invented."""

import datetime as dt
import unittest

from oikonome.engine import budget, forecast, forecast_score
from oikonome.web import report, todayview

from .util import TODAY, add_bill, add_txn, make_db, write_config

D = dt.date
LABEL = "Willow Savings (usual transfer)"
PAYER = "Thornbury Payroll"
DEP = "THORNBURY PAYROLL DIRECT DEP"


def _move(conn, day, amount, *, frm="chk", to="sav"):
    add_txn(conn, day, amount, "AUTO TRANSFER TO SAVINGS", account=frm,
            primary="TRANSFER_OUT", detailed="TRANSFER_OUT_SAVINGS")
    add_txn(conn, day, -amount, "AUTO TRANSFER FROM CHECKING", account=to,
            primary="TRANSFER_IN", detailed="TRANSFER_IN_ACCOUNT_TRANSFER")


class _Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, "
            "balance_current, balance_available) VALUES ('sav', 'it1', "
            "'Willow Savings', 'depository', 'savings', 3000, 3000), "
            "('chk2', 'it1', 'Second Checking', 'depository', 'checking', "
            "100, 100)")
        forecast.forget_learned()

    def tearDown(self):
        self.conn.close()

    def build(self):
        forecast.forget_learned()
        return forecast.build(self.conn, today=TODAY, days=60)

    def walked(self, f=None):
        f = f or self.build()
        return [(d, a) for d, a, p in f["events"] if p == LABEL]


class AfterEachPaycheck(_Base):
    # paydays every other Thursday: 07/09/26 the latest
    PAYDAYS = [D(2026, 7, 9) - dt.timedelta(days=14 * i) for i in range(6)]

    def paychecks(self, amount=1800.0):
        for d in self.PAYDAYS:
            add_txn(self.conn, d, -amount, DEP, account="chk",
                    primary="INCOME")
        add_bill(self.conn, PAYER, amount, frequency="WEEKLY", interval=2,
                 next_due=D(2026, 7, 23), income=True,
                 last_seen=self.PAYDAYS[0])

    def test_a_transfer_after_each_paycheck_is_walked_and_said(self):
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0)
        f = self.build()
        self.assertEqual(self.walked(f), [
            ("2026-07-23", -310.0), ("2026-08-06", -310.0),
            ("2026-08-20", -310.0), ("2026-09-03", -310.0)])
        self.assertEqual(
            f["bank_sweeps"]["payday"][0]["account_name"], "Willow Savings")
        st = report.gather(self.conn, TODAY)
        ctx = todayview.build_context(st)
        want = ("This forecast includes your usual $310 transfer to Willow "
                "Savings after each paycheck.")
        self.assertEqual(ctx["counted_note"], want)
        _s, plain, html = report.build(st)
        self.assertIn(want, plain)
        self.assertIn(want, html)

    def test_a_business_account_is_not_named_in_the_personal_sentence(self):
        """The money still walks; only the business account's name stays
        off the personal page and email."""
        from oikonome.db import tenancy
        ent = self.conn.execute(
            "INSERT INTO business_entity (name, structure) VALUES "
            "('Example Studio LLC', 'single_member_llc') RETURNING id"
        ).fetchone()["id"]
        self.conn.execute("UPDATE accounts SET entity_id = %s WHERE id = 'sav'",
                          (ent,))
        tenancy.set_entity_scope(self.conn)
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0)
        f = self.build()
        (row,) = f["bank_sweeps"]["payday"]
        self.assertEqual(row["account_name"], "another account")
        st = report.gather(self.conn, TODAY)
        ctx = todayview.build_context(st)
        self.assertEqual(ctx["counted_note"],
                         "This forecast includes your usual $310 transfer to "
                         "another account after each paycheck.")
        _s, plain, html = report.build(st)
        self.assertNotIn("Willow", plain)
        self.assertNotIn("Willow", html)

    def test_a_day_late_and_a_little_different_still_counts(self):
        self.paychecks()
        for k, d in enumerate(self.PAYDAYS):
            _move(self.conn, d + dt.timedelta(days=1), 300.0 + 4 * (k % 3))
        walked = self.walked()
        self.assertEqual([d for d, _a in walked],
                         ["2026-07-24", "2026-08-07", "2026-08-21",
                          "2026-09-04"])
        self.assertEqual({a for _d, a in walked}, {-304.0})

    def test_a_payday_without_it_stops_it(self):
        self.paychecks()
        for d in self.PAYDAYS[1:]:
            _move(self.conn, d, 310.0)
        self.assertEqual(self.walked(), [])

    def test_seen_only_twice_it_is_not_walked(self):
        self.paychecks()
        for d in self.PAYDAYS[:2]:
            _move(self.conn, d, 310.0)
        self.assertEqual(self.walked(), [])

    def test_a_transfer_to_a_second_checking_account_is_no_sweep(self):
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0, to="chk2")
        f = self.build()
        self.assertEqual([p for _d, _a, p in f["events"]
                          if "usual transfer" in p], [])

    def test_a_savings_plan_on_that_account_is_not_walked_twice(self):
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0)
        cfg = budget.load_config(self.conn)
        cfg["savings_goals"] = [{"name": "Rainy fund", "account_id": "sav",
                                 "monthly_plan": 620}]
        budget.save_config(self.conn, cfg)
        f = self.build()
        self.assertEqual(self.walked(f), [])
        self.assertTrue(any(p.endswith("(savings plan)")
                            for _d, _a, p in f["events"]))

    def test_a_transfer_dated_today_moves_nothing_learned(self):
        self.paychecks()
        for d in self.PAYDAYS[1:]:
            _move(self.conn, d, 310.0)
        cfg = budget.load_config(self.conn)
        before = self.build()["bank_sweeps"]
        # today's payday and its transfer: tomorrow's facts
        add_txn(self.conn, TODAY, -1800.0, DEP, account="chk",
                primary="INCOME")
        _move(self.conn, TODAY, 310.0)
        kept = forecast.build(self.conn, today=TODAY, days=60)["bank_sweeps"]
        fresh = self.build()["bank_sweeps"]
        self.assertEqual(kept, fresh)
        self.assertEqual(before, fresh)
        self.assertIsNotNone(cfg)

    def test_the_own_transfer_line_counts_only_what_is_not_walked(self):
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0)
        # a move by hand, not walked
        _move(self.conn, D(2026, 6, 30), 700.0)
        st = report.gather(self.conn, TODAY)
        ctx = todayview.build_context(st)
        self.assertEqual(
            ctx["transfers_note"],
            "Other transfers between your own accounts are not in this "
            "forecast unless you set one up as a bill — over the last 60 "
            "days they moved about $700 out of checking.")

    def test_the_sweep_is_recorded_as_a_transfer(self):
        self.paychecks()
        for d in self.PAYDAYS:
            _move(self.conn, d, 310.0)
        row = forecast_score.compact(self.build(), TODAY)
        kinds = {(e[2], e[3]) for e in row["inputs"]["events"]
                 if e[2] == LABEL}
        self.assertEqual(kinds, {(LABEL, "sweep")})


class AtTheStartOfEachMonth(_Base):
    """Each month: on the 1st everything above $1,900 to savings, a
    $2,700 paycheck on the 2nd, $2,100 of rent on the 10th — checking
    ends each month at $2,500, so $600 moves on each 1st."""

    def history(self, months=(4, 5, 6, 7), skip=()):
        self.conn.execute("UPDATE accounts SET balance_current = 2500, "
                          "balance_available = 2500 WHERE id = 'chk'")
        for m in (3, 4, 5, 6, 7):
            if m in months and m not in skip:
                _move(self.conn, D(2026, m, 1), 600.0)
            add_txn(self.conn, D(2026, m, 2), -2700.0, DEP, account="chk",
                    primary="INCOME")
            add_txn(self.conn, D(2026, m, 10), 2100.0, "ZEPHYRINE LETTINGS",
                    account="chk", primary="RENT_AND_UTILITIES")
        add_bill(self.conn, PAYER, 2700.0, next_due=D(2026, 8, 2),
                 income=True, last_seen=D(2026, 7, 2))
        add_bill(self.conn, "Zephyrine Lettings", 2100.0,
                 next_due=D(2026, 8, 10), last_seen=D(2026, 7, 10))

    def test_what_is_above_the_balance_is_walked_each_month(self):
        self.history()
        f = self.build()
        rule = f["bank_sweeps"]["month"][0]
        self.assertEqual(rule["keep"], 1900.0)
        # the fixture card's $250 is paid before the 1st: $350 is above
        self.assertEqual(self.walked(f), [("2026-08-01", -350.0),
                                          ("2026-09-01", -600.0)])
        st = report.gather(self.conn, TODAY)
        self.assertEqual(
            todayview.build_context(st)["counted_note"],
            "This forecast includes the transfer to Willow Savings at the "
            "start of each month of what checking holds above about "
            "$1,900.")

    def test_each_walk_moves_its_own_amount(self):
        self.history()
        f = self.build()
        usual = [(d, a) for d, a, p in f["pace_usual"]["checking_events"]
                 if p == LABEL]
        self.assertEqual(usual, [("2026-08-01", -350.0),
                                 ("2026-09-01", -600.0)])
        # paying every card today leaves the same $350 above the balance;
        # cash after card balances reads its balance as checking
        today_walk = [(d, a) for d, a, p in f["pace_today"]["checking_events"]
                      if p == LABEL]
        self.assertEqual(today_walk[0], ("2026-08-01", -350.0))
        # the walk never moves more than it holds above the balance
        by = dict(f["pace_usual"]["series"])
        self.assertGreaterEqual(by["2026-08-01"], 1900.0 - 0.01)

    def test_a_month_without_it_stops_it(self):
        self.history(skip=(7,))
        f = self.build()
        self.assertEqual(f["bank_sweeps"]["month"], [])
        self.assertEqual(self.walked(f), [])
        st = report.gather(self.conn, TODAY)
        self.assertIsNone(todayview.build_context(st)["counted_note"])


class NothingToWalk(_Base):
    def test_no_sweep_no_sentence_and_the_old_line_is_unchanged(self):
        _move(self.conn, D(2026, 6, 2), 720.0)
        _move(self.conn, D(2026, 7, 1), 640.0)
        f = self.build()
        self.assertEqual(f["bank_sweeps"]["payday"], [])
        self.assertEqual(f["bank_sweeps"]["month"], [])
        st = report.gather(self.conn, TODAY)
        ctx = todayview.build_context(st)
        self.assertIsNone(ctx["counted_note"])
        self.assertTrue(ctx["transfers_note"].startswith(
            "Transfers between your own accounts are not in this forecast"))


if __name__ == "__main__":
    unittest.main()
