"""Estimated income never silences the cash notice (specs/today-figures.md,
"Estimated income never silences the cash notice"): the notice, the
scenarios' lows and the quiet cash line are decided from the walk
without the irregular-income and bonus events (each walk's `firm`); when
those events are what lifts the low above $0, the notice still shows and
says it depends on them — on the page, the phone and both emails. The
chart keeps the walk with them. Figures and names are invented."""

import datetime as dt
import unittest

from oikonome.engine import forecast
from oikonome.web import report, todayview

from .util import TODAY, add_bill, add_txn, make_db, write_config

D = dt.date
MONDAYS = [D(2026, 7, 13) - dt.timedelta(days=7 * i) for i in range(16)]
THURSDAYS = [D(2026, 7, 9) - dt.timedelta(days=7 * i) for i in range(16)]


class _Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        forecast.forget_learned()

    def tearDown(self):
        self.conn.close()

    def context(self):
        forecast.forget_learned()
        st = report.gather(self.conn, TODAY)
        return st, todayview.build_context(st)


class ABonusThatLiftsTheLow(_Base):
    def household(self, bonus=True, rent=8600.0):
        for k in range(13):
            y, m = (2025 + (6 + k) // 12, (6 + k) % 12 + 1)
            d = D(y, m, 28)
            if d < TODAY:
                add_txn(self.conn, d, -3300.0, "ACME PAYROLL DIRECT DEP",
                        account="chk", primary="INCOME",
                        detailed="INCOME_WAGES")
        add_bill(self.conn, "Acme Payroll", 3300.0,
                 next_due=D(2026, 7, 28), income=True,
                 last_seen=D(2026, 6, 28))
        if bonus:
            for d, a in zip([D(2025, 11, 18), D(2026, 2, 18),
                             D(2026, 5, 19)], [3000.0, 4400.0, 3600.0]):
                add_txn(self.conn, d, -a, "ACME BONUS", account="chk",
                        primary="INCOME", detailed="INCOME_WAGES")
        add_bill(self.conn, "Quillmoor Property", rent,
                 next_due=D(2026, 8, 25))

    def test_the_notice_stays_and_says_it_rests_on_the_bonus(self):
        self.household(bonus=False)
        _st, ctx = self.context()
        plain_note = ctx["cash_notice"]
        self.conn.close()
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        self.household()
        st, ctx = self.context()
        note = ctx["cash_notice"]
        self.assertEqual(note["state"], plain_note["state"])
        self.assertEqual(note["amount"], plain_note["amount"])
        self.assertEqual(
            note["text"],
            plain_note["text"][:-1]
            + " unless the expected bonus from Acme Bonus arrives.")
        self.assertEqual(note["depends_on"],
                         "the expected bonus from Acme Bonus")
        # the view's low is the walk without it; the chart keeps it
        usual = ctx["scenarios"][0]
        self.assertEqual(usual["min"], plain_note["amount"])
        self.assertIn("below $0", usual["low_words"])
        self.assertGreater(min(v for _d, v in usual["series"]), 0)
        for summary in (True, False):
            _s, plain, html = report.build(st, summary=summary)
            self.assertIn(note["text"], plain)
            self.assertIn(note["text"], html)

    def test_spending_advice_is_worked_out_without_the_bonus(self):
        # a deeper dip: no daily spending keeps the walk above $0 without
        # the bonus, so none is offered, though with it one would be
        self.household(rent=9800.0)
        for i in range(1, 75):
            add_txn(self.conn, TODAY - dt.timedelta(days=i), 40.0,
                    "MAPLEGROVE MARKET", account="chk",
                    primary="FOOD_AND_DRINK")
        forecast.forget_learned()
        f = forecast.build(self.conn, today=TODAY, days=60)
        self.assertLess(f["pace_usual"]["firm"]["min"], 0)
        self.assertEqual(f["slow_to"], {"rate": None, "scheduled": True})
        _st, ctx = self.context()
        self.assertIsNone(ctx["cash_notice"]["slow_to_per_day"])

    def test_every_low_in_the_reply_is_the_firm_one(self):
        """The Today reply, old shape and new: an installed phone reads
        pace_stmt / pace_now's low beside a notice quoting the firm one."""
        from unittest import mock
        from oikonome.web import api_today
        self.household()
        forecast.forget_learned()
        fc = forecast.build(self.conn, today=TODAY, days=60)
        with mock.patch.object(api_today, "_today", return_value=TODAY):
            forecast.forget_learned()
            reply = api_today.today_full(
                user={"tenant_id": forecast._tenant(self.conn)}, date="")
        reply = reply if isinstance(reply, dict) else reply.model_dump()
        got = reply["forecast"]
        for key in ("pace_now", "pace_stmt"):
            firm = fc[key]["firm"]
            for f in ("min", "min_date", "negative_date", "first_neg_amount"):
                self.assertEqual(got[key][f], firm[f], (key, f))
        for sc in got["scenarios"]:
            self.assertLess(sc["min"], 0, sc["key"])
        # no low anywhere in the reply reads above $0
        bad = []

        def scan(v, path):
            if isinstance(v, dict):
                for k, x in v.items():
                    if (k in ("min", "low") and isinstance(x, (int, float))
                            and not isinstance(x, bool) and x > 0):
                        bad.append(f"{path}.{k}={x}")
                    scan(x, f"{path}.{k}")
            elif isinstance(v, list):
                for i, x in enumerate(v):
                    scan(x, f"{path}[{i}]")
        scan(reply, "reply")
        self.assertEqual(bad, [])

    def test_the_night_keeps_the_low_the_page_quoted(self):
        from oikonome.engine import forecast_score as fs
        from oikonome.sync import landers
        self.household()
        forecast.forget_learned()
        fc = forecast.build(self.conn, today=TODAY, days=60)
        walks = fs.compact(fc, TODAY)["walks"]
        firm = fc["pace_usual"]["firm"]
        self.assertEqual(walks["usual"]["firm_min"], round(firm["min"] * 100))
        self.assertEqual(walks["usual"]["firm_neg_day"],
                         (D.fromisoformat(firm["negative_date"])
                          - TODAY).days)
        self.assertGreater(walks["usual"]["min"], 0)
        self.assertLess(walks["usual"]["firm_min"], 0)
        self.assertTrue(landers._forecast_walks_ok(walks))
        # a night kept before it carried them is read as before
        old = {k: {kk: vv for kk, vv in w.items()
                   if not kk.startswith("firm_")} for k, w in walks.items()}
        self.assertTrue(landers._forecast_walks_ok(old))
        bad = dict(walks, usual=dict(walks["usual"], firm_min="x"))
        self.assertFalse(landers._forecast_walks_ok(bad))

    def test_no_estimate_no_clause(self):
        self.household(bonus=False)
        _st, ctx = self.context()
        self.assertEqual(ctx["cash_notice"]["state"], "tight")
        self.assertIsNone(ctx["cash_notice"]["depends_on"])
        self.assertNotIn("unless", ctx["cash_notice"]["text"])


class IrregularIncomeThatLiftsTheLow(_Base):
    def test_the_notice_says_it_rests_on_irregular_income(self):
        for k, d in enumerate(MONDAYS):
            add_txn(self.conn, d, -(250.0 if k % 2 else 350.0),
                    "PEBBLEBROOK DELIVERIES PAYOUT", account="chk",
                    primary="INCOME", detailed="INCOME_OTHER_INCOME")
        for k, d in enumerate(THURSDAYS):
            add_txn(self.conn, d, -(100.0 if k % 2 else 200.0),
                    "CORVID TUTORING", account="chk", primary="INCOME",
                    detailed="INCOME_OTHER_INCOME")
        # a small stipend is the one paycheck series
        for i in range(9):
            add_txn(self.conn, D(2026, 7, 9) - dt.timedelta(days=14 * i),
                    -500.0, "HARROWGATE STIPEND", account="chk",
                    primary="INCOME", detailed="INCOME_WAGES")
        add_bill(self.conn, "Harrowgate Stipend", 500.0, frequency="WEEKLY",
                 interval=2, next_due=D(2026, 7, 23), income=True,
                 last_seen=D(2026, 7, 9))
        self.conn.execute("UPDATE accounts SET balance_current = 2200, "
                          "balance_available = 2200 WHERE id = 'chk'")
        add_bill(self.conn, "Quillmoor Property", 2600.0,
                 next_due=D(2026, 7, 25))
        _st, ctx = self.context()
        note = ctx["cash_notice"]
        self.assertIn(note["state"], ("tight", "critical"))
        self.assertTrue(note["text"].endswith(
            " unless your irregular income arrives at its slow pace."),
            note["text"])
        self.assertLess(ctx["scenarios"][0]["min"], 0)


class NoDecisionRestsOnAnEstimate(_Base):
    """The month-start transfer of the bank's (everything above $1,900 on
    the 1st) is decided on the walk without the irregular income that
    lands before it: `firm` is the walk the household gets if no estimate
    arrives, and the drawn line is that walk plus the estimates."""

    def household(self):
        from unittest import mock  # noqa: F401
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, "
            "balance_current, balance_available) VALUES ('sav', 'it1', "
            "'Willow Savings', 'depository', 'savings', 3000, 3000)")
        self.conn.execute("UPDATE accounts SET balance_current = 2500, "
                          "balance_available = 2500 WHERE id = 'chk'")
        for m in (3, 4, 5, 6, 7):
            if m > 3:
                add_txn(self.conn, D(2026, m, 1), 600.0,
                        "AUTO TRANSFER TO SAVINGS", account="chk",
                        primary="TRANSFER_OUT",
                        detailed="TRANSFER_OUT_SAVINGS")
                add_txn(self.conn, D(2026, m, 1), -600.0,
                        "AUTO TRANSFER FROM CHECKING", account="sav",
                        primary="TRANSFER_IN",
                        detailed="TRANSFER_IN_ACCOUNT_TRANSFER")
            add_txn(self.conn, D(2026, m, 2), -2700.0,
                    "THORNBURY PAYROLL DIRECT DEP", account="chk",
                    primary="INCOME")
            add_txn(self.conn, D(2026, m, 10), 2100.0, "ZEPHYRINE LETTINGS",
                    account="chk", primary="RENT_AND_UTILITIES")
        add_bill(self.conn, "Thornbury Payroll", 2700.0,
                 next_due=D(2026, 8, 2), income=True,
                 last_seen=D(2026, 7, 2))
        add_bill(self.conn, "Zephyrine Lettings", 2100.0,
                 next_due=D(2026, 8, 10), last_seen=D(2026, 7, 10))
        # irregular income, each deposit taken out again as cash the same
        # day: the balances the month rule reads do not move
        for k, d in enumerate(MONDAYS):
            amt = 250.0 if k % 2 else 350.0
            add_txn(self.conn, d, -amt, "PEBBLEBROOK DELIVERIES PAYOUT",
                    account="chk", primary="INCOME",
                    detailed="INCOME_OTHER_INCOME")
            add_txn(self.conn, d, amt, "ATM CASH WITHDRAWAL", account="chk",
                    primary="TRANSFER_OUT", detailed="TRANSFER_OUT_WITHDRAWAL")

    def test_the_sweep_takes_only_what_the_firm_walk_holds(self):
        from unittest import mock
        self.household()
        forecast.forget_learned()
        f = forecast.build(self.conn, today=TODAY, days=60)
        self.assertTrue(f["irregular_income"])
        self.assertTrue(f["bank_sweeps"]["month"])
        usual = f["pace_usual"]
        first = [(d, a) for d, a, p in usual["checking_events"]
                 if p == "Willow Savings (usual transfer)"][0]
        with mock.patch.object(forecast, "irregular_income",
                               return_value=None):
            forecast.forget_learned()
            off = forecast.build(self.conn, today=TODAY, days=60)
        off_first = [(d, a) for d, a, p in off["pace_usual"]["checking_events"]
                     if p == "Willow Savings (usual transfer)"][0]
        # the same transfer as with no estimate at all
        self.assertEqual(first, off_first)
        for key in ("pace_usual", "pace_due", "pace_today", "pace_now",
                    "pace_low"):
            self.assertEqual(f[key]["firm"]["min"], off[key]["min"], key)
            self.assertEqual(f[key]["firm"]["negative_date"],
                             off[key]["negative_date"], key)
        # the drawn line is that walk plus the estimates, less what a
        # month-start transfer moves of them (it moves whatever checking
        # holds above its balance, the estimates that arrived included)
        est = {}
        for d, a, p in f["events"]:
            if p == forecast.IRREGULAR_LABEL:
                est[d] = est.get(d, 0.0) + a
        keep = f["bank_sweeps"]["month"][0]["keep"]
        caps = {d for d, _a in (
            (d, a) for d, a, p in usual["checking_events"]
            if p == "Willow Savings (usual transfer)")}
        held, offs = 0.0, dict(off["pace_usual"]["series"])
        prev = usual["series"][0][0]
        for d, v in usual["series"][1:]:
            if d in caps:
                pre = offs[prev]
                held = min(pre + held, keep) - min(pre, keep)
            prev = d
            held += est.get(d, 0.0)
            self.assertAlmostEqual(v, offs[d] + held, places=2)


if __name__ == "__main__":
    unittest.main()
