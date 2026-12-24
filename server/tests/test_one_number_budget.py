"""The one-number budget (specs/one-number-budget.md): a household may judge
its month against ONE figure — this month's income less this month's bills
less its savings plan — instead of category budgets.

The invented household used throughout: $4,000 a month of take-home, rent
of $1,500, a $500 savings plan, so $2,000 for everything else. Every
figure here is invented.
"""

import copy
import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import budget, forecast
from oikonome.notify import render
from oikonome.web import lenses, report, todayview

from .util import (add_bill, add_ledger_history, add_txn, freeze_month,
                   make_db)

TODAY = dt.date(2026, 3, 18)          # a Wednesday; 14 days left, today in
FIRST = TODAY.replace(day=1)
CATEGORY_KEYS = ("food_monthly", "other_monthly", "custom_buckets",
                 "dynamic_variable_budget")


def household(conn, *, mode="one_number", income=4000.0, saved=500.0,
              rent=1500.0, rent_paid=True, history=True, **over):
    """The invented household: typed income, rent on the 5th, a savings
    plan, and category budgets that the one number must never read."""
    cfg = {"food_monthly": 600.0, "other_monthly": 900.0,
           "dynamic_variable_budget": False,
           "custom_buckets": [{"name": "Pets", "monthly": 80.0,
                               "parent": "other",
                               "merchants": ["pine pet supply"],
                               "categories": []}]}
    if income:
        cfg["budgeted_income_monthly"] = income
    if saved:
        cfg["savings_goals"] = [{"name": "Savings", "monthly_plan": saved}]
    if mode == "one_number":
        cfg["budget_mode"] = "one_number"
    cfg.update(over)
    budget.save_config(conn, cfg)
    if history:
        add_ledger_history(conn, TODAY)
    if rent:
        add_bill(conn, "Maple Rentals", rent,
                 next_due=TODAY.replace(day=5),
                 last_seen=(FIRST - dt.timedelta(days=24)))
        if rent_paid:
            add_txn(conn, TODAY.replace(day=5), rent, "MAPLE RENTALS",
                    primary="RENT_AND_UTILITIES", account="chk")


def status(conn, today=TODAY, **kw):
    st = budget.month_status(conn, today, **kw)
    st["today"] = today
    return st


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()


class OneNumberBudgetBehaviour(Base):
    """A household on the one-number budget sees one figure, is told when
    spending passes it, and sees no category budgets."""

    def test_one_number_tells_me_if_i_am_over_it(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 1900.0, "PINE OUTFITTERS")
        st = status(self.conn)
        one = st["one_number"]
        self.assertEqual((one["state"], one["allowed"], one["left"]),
                         ("ok", 2000, 100))
        self.assertEqual(st["verdict"], "ON BUDGET")
        # one more purchase takes it past the number: it says so, absolutely
        add_txn(self.conn, TODAY.replace(day=10), 230.0, "BIRCH HARDWARE")
        st = status(self.conn)
        one = st["one_number"]
        self.assertEqual((one["state"], one["over_by"]), ("over", 130))
        self.assertEqual(one["headline"], "Over by $130 this month")
        self.assertEqual(st["verdict"], "OVER BUDGET")

    def test_the_one_number_is_income_less_bills_less_savings_and_moves_with_them(
            self):
        household(self.conn)
        one = status(self.conn)["one_number"]
        self.assertEqual(one["legs"], {"income": 4000, "bills": 1500,
                                       "saved": 500, "allowed": 2000})
        self.assertEqual(one["line"], "$4,000 in − $1,500 bills − $500 "
                                      "savings = $2,000 for everything else")
        # a new bill lowers it; nobody typed the number
        add_bill(self.conn, "Cedar Power", 120.0,
                 next_due=TODAY.replace(day=25),
                 last_seen=FIRST - dt.timedelta(days=4))
        self.assertEqual(status(self.conn)["one_number"]["allowed"],
                         2000 - 120)
        # a raise of $300 lifts it by $300
        with budget.config_txn(self.conn) as cfg:
            cfg["budgeted_income_monthly"] = 4000.0 + 300
        self.assertEqual(status(self.conn)["one_number"]["allowed"],
                         2000 - 120 + 300)
        # a savings plan $200 bigger lowers it by $200
        with budget.config_txn(self.conn) as cfg:
            cfg["savings_goals"] = [{"name": "Savings", "monthly_plan": 700}]
        self.assertEqual(status(self.conn)["one_number"]["allowed"],
                         2000 - 120 + 300 - 200)

    def test_every_purchase_lowers_the_one_total_and_no_category_budget_shows(
            self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=7), 90.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, TODAY.replace(day=8), 40.0, "JUNIPER BISTRO",
                primary="FOOD_AND_DRINK")
        st = status(self.conn)
        one = st["one_number"]
        self.assertEqual(one["headline"], "$1,870 of $2,000 left this month")
        self.assertEqual(one["day_line"], "$133 a day for the 14 days left")
        # no Food line, no category budget, no bar for one
        st.update(savings_goals=[], yesterday_rows=[], yesterday=TODAY)
        rows, _total = todayview.today_map(st)
        self.assertEqual([r["label"] for r in rows if r["judged"]],
                         ["Everything else"])
        self.assertEqual(rows[0]["actual"], 130.0)
        self.assertEqual(rows[0]["budget"], 2000.0)
        self.assertFalse(any(r["label"] in ("Food", "Pets") for r in rows))
        self.assertEqual(st["buckets"]["food"]["month_budget"], 0.0)
        self.assertEqual(st["buckets"]["other"]["children"], [])
        # the categories themselves are still on the rows
        self.assertEqual({r["category"] for r in
                          st["buckets"]["variable"]["rows"]},
                         {"FOOD AND DRINK"})

    def test_over_mid_month_says_over_by_and_the_forecast_does_not_move(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 2130.0, "PINE OUTFITTERS")
        st = status(self.conn)
        self.assertEqual(st["one_number"]["headline"],
                         "Over by $130 this month")
        face = todayview.hero_face(st)
        self.assertEqual(face["pace_line"], "Over by $130 this month")
        # the forecast reads the spending and the plan, never the verdict:
        # the same walk whatever the month is called
        walked = forecast._build(self.conn, TODAY)
        real = budget.month_status

        def not_over(*a, **kw):
            out = real(*a, **kw)
            out.update(verdict="ON BUDGET", variance=0.0, tolerance=999.0,
                       variable_expected=0.0, variable_budget_paced=0.0,
                       month_remaining_paced=0.0, reasons=[], why=None)
            return out
        with mock.patch.object(budget, "month_status", not_over):
            calm = forecast._build(self.conn, TODAY)
        self.assertEqual(walked, calm)


class TheForecastReadsOnlyItsOwnPlanFigures(Base):
    def test_being_over_mid_month_does_not_move_the_forecast(self):
        """Rewriting every verdict field leaves the walk identical to one
        computed from `forecast_plan` alone — over the number, and under
        it with a sweep goal waiting on what the month leaves."""
        real = budget.month_status

        def only_the_plan(*a, **kw):
            out = real(*a, **kw)
            for k in ("verdict", "variance", "tolerance", "plan_surplus",
                      "sweep_available", "variable_expected",
                      "variable_budget_paced", "month_remaining_paced",
                      "plan_line", "plan_legs", "one_number"):
                out[k] = None
            for k in ("food", "other"):
                out["buckets"][k]["month_budget"] = 123456.0
            out["buckets"].pop("variable", None)
            return out
        for spent in (2130.0, 300.0):
            with self.subTest(spent=spent):
                conn = make_db()
                try:
                    household(conn, savings_goals=[
                        {"name": "Savings", "monthly_plan": 500},
                        {"name": "Trip", "monthly_plan": 200,
                         "mode": "sweep"}])
                    add_txn(conn, TODAY.replace(day=9), spent,
                            "PINE OUTFITTERS")
                    walked = forecast._build(conn, TODAY)
                    with mock.patch.object(budget, "month_status",
                                           only_the_plan):
                        blind = forecast._build(conn, TODAY)
                    self.assertEqual(walked, blind)
                    # and the plan it walks is the one number
                    self.assertEqual(forecast.plan_figures(
                        real(conn, TODAY))["variable_month"], 2000.0)
                finally:
                    conn.close()

    def test_one_number_forecast_equals_a_category_plan_of_the_same_size(
            self):
        """The forecast's plan floor in this mode is the one number: the
        walk is the walk of a category plan worth the same $2,000."""
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 300.0, "PINE OUTFITTERS")
        one = forecast._build(self.conn, TODAY)
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
            cfg.update(food_monthly=800.0, other_monthly=1200.0,
                       custom_buckets=[])
        self.assertEqual(
            forecast.plan_figures(status(self.conn))["variable_month"],
            2000.0)
        by_category = forecast._build(self.conn, TODAY)
        self.assertEqual(one, by_category)

    def test_a_young_ledger_walks_the_one_number_as_its_plan(self):
        """With too few days of ledger to measure a pace, the forecast
        burns the plan's daily: in this mode the one number over the
        month's days, whether or not the month is over it."""
        household(self.conn, history=False, rent=None)
        add_txn(self.conn, TODAY - dt.timedelta(days=2), 40.0,
                "ALDER GROCERY", primary="FOOD_AND_DRINK")
        st = status(self.conn)
        self.assertEqual(st["forecast_plan"]["variable_month"], 3500.0)
        pace = forecast.forecast_pace(self.conn, TODAY, memo={})
        self.assertEqual(pace["basis"], "plan")
        self.assertEqual(pace["plan_daily"], 3500.0 / 31)
        self.assertEqual(pace["daily"], 3500.0 / 31)
        # far over the month's share: the verdict turns, the pace stays
        add_txn(self.conn, TODAY - dt.timedelta(days=1), 3000.0,
                "PINE OUTFITTERS")
        self.assertEqual(status(self.conn)["verdict"], "OVER BUDGET")
        over = forecast.forecast_pace(self.conn, TODAY, memo={})
        self.assertEqual((over["basis"], over["daily"]),
                         ("plan", 3500.0 / 31))
        # and it is the pace of a category plan of the same size
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
            cfg.update(food_monthly=1500.0, other_monthly=2000.0,
                       custom_buckets=[])
        same = forecast.forecast_pace(self.conn, TODAY, memo={})
        self.assertEqual((same["basis"], same["daily"]),
                         ("plan", 3500.0 / 31))

    def test_the_forecast_reads_the_category_plan_as_it_always_did(self):
        """By category the forecast's plan figures are the category
        figures themselves — the variable budgets, the plan's surplus and
        the pace variance — so no walk moved when the block was added."""
        household(self.conn, mode="categories", savings_goals=[
            {"name": "Savings", "monthly_plan": 500},
            {"name": "Trip", "monthly_plan": 200, "mode": "sweep"}])
        add_txn(self.conn, TODAY.replace(day=9), 700.0, "PINE OUTFITTERS")
        st = status(self.conn)
        b = st["buckets"]
        self.assertEqual(st["forecast_plan"], {
            "variable_month": (b["food"]["month_budget"]
                               + b["other"]["month_budget"]),
            "surplus": st["plan_surplus"],
            "pace_variance": st["variance"], "surplus_fixed": False})
        self.assertEqual(st["budget_mode"], "categories")
        self.assertIsNone(st["one_number"])
        self.assertNotIn("variable", b)
        # and a status without the block (an older caller's) walks alike
        walked = forecast._build(self.conn, TODAY)
        real = budget.month_status

        def without_block(*a, **kw):
            out = real(*a, **kw)
            out.pop("forecast_plan")
            return out
        with mock.patch.object(budget, "month_status", without_block):
            legacy = forecast._build(self.conn, TODAY)
        self.assertEqual(walked, legacy)

    def test_today_renders_in_one_number_mode_with_no_income_source(self):
        household(self.conn, income=None)
        add_txn(self.conn, TODAY.replace(day=9), 300.0, "PINE OUTFITTERS")
        st = status(self.conn)
        self.assertEqual(st["one_number"]["state"], "no_income")
        self.assertEqual(st["one_number"]["headline"], budget.ONE_NUMBER_ASK)
        self.assertEqual(st["forecast_plan"]["variable_month"], 0)
        self.assertFalse(budget.budgets_set(self.conn))
        todayview.hero_face(st)                 # no TypeError
        forecast._build(self.conn, TODAY)  # nor here
        st = report.gather(self.conn, TODAY)
        todayview.build_context(st)


class TurningItOnAndOff(Base):
    def test_turning_the_one_number_on_and_off_keeps_category_budgets(self):
        household(self.conn, mode="categories")
        add_txn(self.conn, TODAY.replace(day=9), 300.0, "PINE OUTFITTERS")

        def stored():
            row = self.conn.execute(
                "SELECT config FROM tenant_settings").fetchone()["config"]
            return {k: copy.deepcopy(row.get(k)) for k in CATEGORY_KEYS}

        def printed():
            st = status(self.conn)
            return {k: copy.deepcopy(st[k]) for k in (
                "verdict", "variance", "tolerance", "plan_line", "plan_legs",
                "plan_surplus", "variable_budget_paced", "why", "reasons")}
        before, said = stored(), printed()
        with budget.config_txn(self.conn) as cfg:
            cfg["budget_mode"] = "one_number"
        self.assertEqual(status(self.conn)["budget_mode"], "one_number")
        self.assertEqual(stored(), before)
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
        self.assertEqual(stored(), before)
        self.assertEqual(printed(), said)


class WhatTheNumberCounts(Base):
    def test_a_bill_paid_before_it_is_due_does_not_lower_the_one_number(self):
        """Next month's rent, autopaid on the 28th, is next month's bill:
        this month's number and this month's spending stay where they
        were."""
        household(self.conn)
        before = status(self.conn, TODAY.replace(day=30))["one_number"]
        add_txn(self.conn, TODAY.replace(day=28), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        after = status(self.conn, TODAY.replace(day=30))["one_number"]
        self.assertEqual((after["allowed"], after["spent"]),
                         (before["allowed"], before["spent"]))
        self.assertEqual(after["allowed"], 2000)
        # ...and next month already counts it, once
        nxt = status(self.conn, dt.date(2026, 4, 2))["one_number"]
        self.assertEqual(nxt["legs"]["bills"], 1500)

    def test_a_bill_paid_above_its_plan_takes_what_it_cost_once(self):
        household(self.conn, rent_paid=False)
        add_txn(self.conn, TODAY.replace(day=5), 1500.0 + 80, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        one = status(self.conn)["one_number"]
        self.assertEqual((one["legs"]["bills"], one["allowed"], one["spent"]),
                         (1500 + 80, 2000 - 80, 0))

    def test_a_savings_transfer_does_not_lower_the_one_number(self):
        household(self.conn)
        before = status(self.conn)["one_number"]
        add_txn(self.conn, TODAY.replace(day=6), 500.0,
                "TRANSFER TO SAVINGS", primary="TRANSFER_OUT", account="chk")
        after = status(self.conn)["one_number"]
        self.assertEqual((after["allowed"], after["spent"], after["left"]),
                         (before["allowed"], before["spent"], before["left"]))

    def test_a_paired_refund_gives_back_once(self):
        household(self.conn)
        buy = add_txn(self.conn, TODAY.replace(day=7), 200.0,
                      "PINE OUTFITTERS")
        back = add_txn(self.conn, TODAY.replace(day=9), -200.0,
                       "PINE OUTFITTERS REFUND")
        # unpaired, a refund gives nothing back (as by category)
        self.assertEqual(status(self.conn)["one_number"]["spent"], 200)
        self.conn.execute(
            "INSERT INTO reimbursements (expense_id, reimburse_id, amount, "
            "partial) VALUES (%s, %s, 200, 1)", (buy, back))
        one = status(self.conn)["one_number"]
        self.assertEqual((one["spent"], one["left"]), (0, 2000))

    def test_an_annual_pool_lowers_the_number_only_in_the_month_it_is_used(
            self):
        household(self.conn)
        add_bill(self.conn, "Fir Insurance", 600.0, bill_type="envelope",
                 frequency=None, interval=12)
        self.assertEqual(status(self.conn)["one_number"]["allowed"], 2000)
        add_txn(self.conn, TODAY.replace(day=11), 600.0, "FIR INSURANCE")
        one = status(self.conn)["one_number"]
        self.assertEqual((one["legs"]["bills"], one["allowed"], one["spent"]),
                         (2100, 1400, 0))

    def test_a_monthly_pool_takes_its_whole_share_and_the_spill_is_spending(
            self):
        household(self.conn)
        add_bill(self.conn, "Corner Coffee", 100.0, bill_type="envelope")
        add_txn(self.conn, TODAY.replace(day=11), 130.0, "CORNER COFFEE",
                primary="FOOD_AND_DRINK")
        one = status(self.conn)["one_number"]
        self.assertEqual((one["legs"]["bills"], one["allowed"], one["spent"]),
                         (1600, 1900, 30))


class NoIncomeAndNoRoom(Base):
    def test_no_income_asks_for_the_paycheck_and_prints_no_verdict(self):
        household(self.conn, income=None)
        add_txn(self.conn, TODAY.replace(day=9), 300.0, "PINE OUTFITTERS")
        self.assertFalse(budget.plan_in_use(budget.load_config(self.conn),
                                            self.conn, TODAY))
        # the one gate every reader obeys: no plan, so nobody prints one
        self.assertFalse(budget.budgets_set(self.conn))
        self.assertEqual(
            lenses.month_standing(self.conn, TODAY.year, TODAY.month, TODAY),
            "no_budget")
        d = lenses.month_summary(self.conn, TODAY.year, TODAY.month,
                                 today=TODAY)
        self.assertIsNone(d["verdict"])
        self.assertFalse(budget.snapshot_month(self.conn, TODAY))
        one = status(self.conn)["one_number"]
        self.assertEqual(one["headline"],
                         "Add your paycheck under Bills & Income to see "
                         "what's left to spend.")
        self.assertEqual(one["note"], "Spent $300 this month")
        self.assertIsNone(one["allowed"])

    def test_a_standing_income_of_zero_is_no_income(self):
        household(self.conn, income=None, income_scenarios=[
            {"name": "leave", "take_home": 0, "cadence": "biweekly"}],
            active_scenario="leave")
        self.assertFalse(budget.budgets_set(self.conn))

    def test_bills_above_income_never_print_a_negative_left(self):
        household(self.conn, income=1800.0)
        one = status(self.conn)["one_number"]
        self.assertEqual((one["state"], one["allowed"], one["left"],
                          one["short_by"]), ("no_room", 0, 0, 200))
        self.assertEqual(one["headline"], "Nothing left this month")
        self.assertEqual(one["note"], "Bills and savings take $200 more "
                                      "than this month's income")
        add_txn(self.conn, TODAY.replace(day=9), 75.0, "PINE OUTFITTERS")
        st = status(self.conn)
        one = st["one_number"]
        self.assertEqual(one["headline"], "Over by $75 this month")
        self.assertEqual(st["verdict"], "OVER BUDGET")
        self.assertGreaterEqual(one["left"], 0)
        face = todayview.hero_face(st)
        printed = " ".join([face["pace_line"], face["month_words"],
                            one["line"], one["note"]])
        self.assertNotIn("-$", printed)
        self.assertNotIn("$-", printed)

    def test_the_verdict_is_never_none_in_one_number_mode(self):
        for income, spend in ((4000.0, 0.0), (4000.0, 2500.0),
                              (1800.0, 0.0), (1800.0, 40.0), (None, 40.0)):
            with self.subTest(income=income, spend=spend):
                conn = make_db()
                try:
                    household(conn, income=income)
                    if spend:
                        add_txn(conn, TODAY.replace(day=9), spend,
                                "PINE OUTFITTERS")
                    st = report.gather(conn, TODAY)
                    self.assertIn(st["verdict"],
                                  ("ON BUDGET", "OVER BUDGET"))
                    face = todayview.hero_face(st)
                    self.assertTrue(face["pace_line"])
                    subject, plain, _html = report.build(st)[:3]
                    self.assertTrue(subject and plain)
                    self.assertTrue(render.short_daily(st))
                    d = lenses.month_summary(conn, TODAY.year, TODAY.month,
                                             today=TODAY)
                    self.assertIn(d["verdict"],
                                  ("ON BUDGET", "OVER BUDGET", None))
                    self.assertEqual(d["verdict"] is None, income is None)
                finally:
                    conn.close()


class Paychecks(Base):
    """A household whose income is its paychecks: $2,000 every other
    Friday, landing in checking."""

    def setUp(self):
        super().setUp()
        household(self.conn, income=None)
        # paydays this month: Fri 03/06 and Fri 03/20
        add_bill(self.conn, "Northstar Payroll", 2000.0, income=True,
                 frequency="WEEKLY", interval=2,
                 next_due=dt.date(2026, 3, 6),
                 last_seen=dt.date(2026, 2, 20))
        for d in (dt.date(2026, 1, 9), dt.date(2026, 1, 23),
                  dt.date(2026, 2, 6), dt.date(2026, 2, 20)):
            self.pay(d)

    def pay(self, day, amount=2000.0):
        return add_txn(self.conn, day, -amount, "NORTHSTAR PAYROLL",
                       primary="INCOME", account="chk")

    def one(self, today):
        return status(self.conn, today)["one_number"]

    def test_this_months_paychecks_are_the_income(self):
        self.pay(dt.date(2026, 3, 6))
        one = self.one(TODAY)
        self.assertEqual(one["income_source"], "paychecks")
        self.assertEqual((one["legs"]["income"], one["allowed"]),
                         (4000, 2000))

    def test_a_one_off_deposit_raises_this_months_number(self):
        self.pay(dt.date(2026, 3, 6))
        before = self.one(TODAY)["allowed"]
        add_txn(self.conn, dt.date(2026, 3, 10), -350.0, "TAX REFUND",
                primary="INCOME", account="chk")
        self.assertEqual(self.one(TODAY)["allowed"], before + 350)

    def test_a_one_off_deposit_does_not_move_a_typed_income(self):
        with budget.config_txn(self.conn) as cfg:
            cfg["disabled_bills"] = ["Northstar Payroll"]
            cfg["budgeted_income_monthly"] = 4000.0
        add_txn(self.conn, dt.date(2026, 3, 10), -350.0, "TAX REFUND",
                primary="INCOME", account="chk")
        one = self.one(TODAY)
        self.assertEqual((one["income_source"], one["allowed"]),
                         ("typed", 2000))

    def test_a_paycheck_a_day_late_does_not_flip_the_one_number(self):
        # the check due Friday 03/06 has not arrived
        add_txn(self.conn, dt.date(2026, 3, 4), 1900.0, "PINE OUTFITTERS")
        on_payday = self.one(dt.date(2026, 3, 6))
        self.assertEqual((on_payday["state"], on_payday["allowed"]),
                         ("ok", 2000))
        # Monday: one business day late — still expected, still not over
        monday = self.one(dt.date(2026, 3, 9))
        self.assertEqual((monday["state"], monday["allowed"]), ("ok", 2000))
        # Wednesday is the third business day; Thursday it drops
        self.assertEqual(self.one(dt.date(2026, 3, 11))["allowed"], 2000)
        gone = status(self.conn, dt.date(2026, 3, 12))
        self.assertEqual(gone["one_number"]["allowed"], 0)
        self.assertEqual(gone["verdict"], "OVER BUDGET")
        # the month's own income figure never counted the late check
        self.assertEqual(status(self.conn, dt.date(2026, 3, 9))["income"],
                         2000.0)

    def test_a_bonus_paid_with_a_check_does_not_size_the_checks_still_due(
            self):
        """The check still due is expected at the regular check's size,
        not at a day that also carried a bonus: counting the bonus again
        in every later check would hand out money that is not coming."""
        self.pay(dt.date(2026, 3, 6))
        self.pay(dt.date(2026, 3, 6), 900.0)        # a bonus, the same day
        one = self.one(TODAY)
        # $2,900 landed + the $2,000 check due 03/20
        self.assertEqual(one["legs"]["income"], 4900)
        self.assertEqual(one["allowed"], 4900 - 1500 - 500)

    def test_a_bonus_paid_inside_one_check_does_not_size_the_checks_still_due(
            self):
        self.pay(dt.date(2026, 3, 6), 2900.0)
        self.assertEqual(self.one(TODAY)["legs"]["income"], 4900)

    def test_a_late_check_after_a_bonus_is_waited_for_at_the_regular_size(
            self):
        self.pay(dt.date(2026, 3, 6))
        self.pay(dt.date(2026, 3, 6), 900.0)
        # Mon 03/23: the check due Fri 03/20 is one business day late
        self.assertEqual(self.one(dt.date(2026, 3, 23))["legs"]["income"],
                         4900)

    def test_a_raise_that_held_sizes_the_checks_still_due(self):
        """Two checks in a row at the new pay are the new pay, not a
        bonus: the check still due is expected at it."""
        self.pay(dt.date(2026, 3, 6), 2900.0)
        self.pay(dt.date(2026, 3, 20), 2900.0)
        # weekly from here would be another fixture; read the next month
        april = self.one(dt.date(2026, 4, 1))
        # due 04/03 and 04/17, each at the pay that held
        self.assertEqual(april["legs"]["income"], 5800)

    def test_a_check_out_of_the_ordinary_never_sizes_the_one_still_due(
            self):
        """The check due 03/20 is waited for at the regular $2,000 after
        a catch-up check paying two periods at once, after a deposit too
        far from the series' amount to be its check (more than twice it,
        or under half), and after a small check that follows a bonus: the
        bonus comes off the newest check only, never off an older one."""
        def due():
            return budget.expected_income_remaining(
                self.conn, budget.load_config(self.conn), TODAY)
        cases = {"a catch-up check": [(dt.date(2026, 3, 6), 4000.0)],
                 "more than twice the check": [(dt.date(2026, 3, 6), 4600.0)],
                 "under half the check": [(dt.date(2026, 3, 6), 700.0)]}
        for name, pays in cases.items():
            with self.subTest(name):
                ids = [self.pay(d, a) for d, a in pays]
                self.assertEqual(due(), 2000.0)
                self.conn.execute(
                    "DELETE FROM transactions WHERE id = ANY(%s)", (ids,))
        # the bonus was two checks ago; the newest check is a regular one
        self.assertEqual(self.conn.execute(
            "UPDATE transactions SET amount = -2900 "
            "WHERE date = %s AND name = 'NORTHSTAR PAYROLL'",
            (dt.date(2026, 2, 20),)).rowcount, 1)
        self.pay(dt.date(2026, 3, 6))
        self.assertEqual(due(), 2000.0)

    def test_every_reader_sizes_the_check_still_due_apart_from_a_bonus(
            self):
        """The month's still-due income is one figure for every reader:
        the one number, the month's own income fields in both modes,
        Today's and the email's "paychecks still due" and the month-end
        figure that adds them all count the due check at the regular
        check's size, never at a deposit that carried a bonus."""
        self.pay(dt.date(2026, 3, 6), 2900.0)       # $900 of it a bonus
        self.assertEqual(self.one(TODAY)["legs"]["income"], 4900)
        on = report.gather(self.conn, TODAY)
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
        off = report.gather(self.conn, TODAY)
        self.assertIsNone(off["one_number"])
        for name, st in (("one number", on), ("by category", off)):
            with self.subTest(name):
                self.assertEqual((st["income"], st["income_received"],
                                  st["income_expected"]),
                                 (4900.0, 2900.0, 2000.0))
                self.assertEqual(st["income_due_total"], 2000.0)
                self.assertEqual(st["after_cards_bills_paychecks"],
                                 round(st["after_cards_bills"] + 2000.0, 2))
                self.assertIn("+$2,000", report.build(st)[1])
        self.assertEqual(
            budget.expected_income_remaining(
                self.conn, budget.load_config(self.conn), TODAY), 2000.0)

    def test_a_late_paycheck_is_not_waited_for_by_category(self):
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
        with mock.patch.object(budget, "business_days_late",
                               side_effect=AssertionError("not asked")):
            st = status(self.conn, dt.date(2026, 3, 9))
        self.assertEqual(st["income"], 2000.0)

    def test_a_month_with_nothing_landed_yet_falls_back_to_the_standing_income(
            self):
        """A month whose checks have all passed their grace with nothing
        landed has no income of its own to read; the number stands on the
        ordinary month's income rather than on nothing."""
        with mock.patch.object(budget, "_month_income_and_late",
                               return_value=(None, None, None, 0.0)):
            st = status(self.conn, TODAY)
        one = st["one_number"]
        self.assertEqual(one["income_source"], "standing")
        self.assertGreater(one["legs"]["income"], 0)
        self.assertEqual(one["legs"]["income"],
                         round(budget.standing_income(
                             self.conn, budget.load_config(self.conn),
                             TODAY)))
        self.assertIn(st["verdict"], ("ON BUDGET", "OVER BUDGET"))


class ShortLedger(Base):
    def test_a_ledger_begun_mid_month_is_scaled_once(self):
        """A ledger that began on the 16th may spend the number's share of
        the days from the 16th on — taken from the ordinary month's
        income, never from the part-month's deposits, so it is not shrunk
        twice."""
        household(self.conn, history=False, rent=None)
        add_txn(self.conn, dt.date(2026, 3, 16), 40.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        st = status(self.conn)
        one = st["one_number"]
        share = st["month_share"]
        self.assertEqual(share, 16 / 31)
        self.assertEqual(one["legs"]["allowed"], 3500)
        self.assertEqual(one["allowed"], round(3500 * 16 / 31))
        self.assertEqual(one["paced_from"], "2026-03-16")
        self.assertIn("from 03/16 on", one["line"])
        self.assertEqual(st["variable_budget_paced"], 3500 * 16 / 31)


class ClosedMonths(Base):
    def test_a_one_number_month_with_no_category_budget_is_frozen_at_close(
            self):
        household(self.conn, food_monthly=0.0, other_monthly=0.0,
                  custom_buckets=[])
        self.assertTrue(budget.plan_in_use(budget.load_config(self.conn),
                                           self.conn, TODAY))
        self.assertTrue(budget.snapshot_month(
            self.conn, dt.date(2026, 2, 28)))
        self.assertEqual(
            budget.budget_mode(budget.snapshot_config(self.conn, 2026, 2)),
            "one_number")
        self.assertGreaterEqual(budget.backfill_snapshots(self.conn, TODAY),
                                0)

    def test_one_number_mode_counts_as_a_budget(self):
        household(self.conn, food_monthly=0.0, other_monthly=0.0,
                  custom_buckets=[])
        self.assertTrue(budget.budgets_set(self.conn))
        self.assertEqual(
            lenses.month_standing(self.conn, TODAY.year, TODAY.month, TODAY),
            "judged")
        # by category the same household has no budget at all
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
        self.assertFalse(budget.budgets_set(self.conn))

    def test_a_closed_month_is_judged_in_the_mode_it_closed_under(self):
        household(self.conn)
        add_txn(self.conn, dt.date(2026, 2, 6), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 2, 10), 1700.0, "PINE OUTFITTERS")
        freeze_month(self.conn, 2026, 2)        # closed on one number
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")              # by category from March
        feb = lenses.month_summary(self.conn, 2026, 2, today=TODAY)
        self.assertEqual(feb["budget_mode"], "one_number")
        self.assertEqual(feb["verdict"], "ON BUDGET")
        self.assertEqual(feb["variable_budget"], 2000.0)
        self.assertEqual([r["label"] for r in feb["plan_rows"]
                          if r["judged"]], ["Everything else"])
        mar = lenses.month_summary(self.conn, 2026, 3, today=TODAY)
        self.assertEqual(mar["budget_mode"], "categories")
        self.assertIn("Food", [r["label"] for r in mar["plan_rows"]])

    def year_of(self, first, then):
        """A year whose January ran under `first` and whose February (the
        running month there) runs under `then`."""
        household(self.conn, mode=first)
        add_txn(self.conn, dt.date(2026, 1, 5), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 1, 12), 1000.0, "PINE OUTFITTERS")
        freeze_month(self.conn, 2026, 1)
        with budget.config_txn(self.conn) as cfg:
            if then == "one_number":
                cfg["budget_mode"] = "one_number"
            else:
                cfg.pop("budget_mode")
        add_txn(self.conn, dt.date(2026, 2, 6), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 2, 10), 900.0, "PINE OUTFITTERS",
                primary="GENERAL_MERCHANDISE")
        return lenses.year_summary(self.conn, 2026,
                                   today=dt.date(2026, 2, 28))

    def test_a_year_mixing_modes_sums_each_months_own_margin(self):
        """Whichever way the household switched, the Year map's judged
        rows add up to what its month cells show: the category rows carry
        the category months, and the one-number months are a row of their
        own under them."""
        for first, then in (("categories", "one_number"),
                            ("one_number", "categories")):
            with self.subTest(first=first, then=then):
                self.conn.close()
                self.conn = make_db()
                y = self.year_of(first, then)
                cells = [c for c in y["cells"]
                         if c["status"] in ("final", "projected")]
                self.assertEqual(len(cells), 2)
                judged = [r for r in y["plan_rows"] if r["judged"]]
                labels = [r["label"] for r in judged]
                self.assertIn("Everything else (one number)", labels)
                self.assertIn("Everything else", labels)
                self.assertEqual(
                    round(sum(r["actual"] for r in judged), 2),
                    round(sum(c["variable_actual"] for c in cells), 2))
                self.assertEqual(
                    round(sum(r["budget"] for r in judged), 2),
                    round(sum(c["variable_budget"] for c in cells), 2))
                self.assertEqual(
                    round(sum(r["actual"] for r in judged), 2), 1900.0)
                # the one-number months' row: their pool, judged whole
                one = next(r for r in judged
                           if r["label"] == "Everything else (one number)")
                self.assertEqual(one["budget"], 2000.0)
                self.assertNotIn("pace", one["status"]["text"])
                self.assertEqual(y["buckets_annual"]["variable"]["actual"],
                                 one["actual"])
                # each row opens the months it sums
                led = lenses.year_bucket_ledger(
                    self.conn, "variable", 2026, dt.date(2026, 2, 28))
                self.assertEqual(round(led["amount"], 2), one["actual"])
                other = lenses.year_bucket_ledger(
                    self.conn, "other", 2026, dt.date(2026, 2, 28))
                self.assertEqual(len(other["months"]), 1)
                # the yearly mail's bars add up to the line above them
                from oikonome.web import lens_email
                ctx = lens_email.year_mail_context(y, 2026)
                bars = [r for r in ctx["rows"]
                        if r["label"] in ("Food", "Pets", "Everything else",
                                          "Everything else (one number)")]
                self.assertEqual(round(sum(r["actual"] for r in bars), 2),
                                 1900.0)
                self.assertEqual(
                    round(sum(r["plan"] for r in bars), 2),
                    round(sum(c["variable_budget"] for c in cells), 2))

    def test_a_year_on_one_number_throughout_has_the_one_row(self):
        y = self.year_of("one_number", "one_number")
        judged = [r for r in y["plan_rows"] if r["judged"]]
        self.assertEqual([r["label"] for r in judged], ["Everything else"])
        self.assertEqual((judged[0]["actual"], judged[0]["budget"]),
                         (1900.0, 4000.0))

    def test_a_past_day_in_an_earlier_month_counts_that_months_bills(self):
        """Looking back at a day of a month that is over, the one number
        is still income less that month's bills: never "$0 bills", and the
        rent is a bill there, not everyday spending."""
        household(self.conn)
        add_txn(self.conn, dt.date(2026, 2, 5), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 2, 10), 300.0, "PINE OUTFITTERS")
        noon = dt.datetime.combine(TODAY, dt.time(12))
        with mock.patch("oikonome.localtime.now_local", return_value=noon):
            st = report.gather(self.conn, dt.date(2026, 2, 20), live=False)
        one = st["one_number"]
        self.assertEqual(one["legs"], {"income": 4000, "bills": 1500,
                                       "saved": 500, "allowed": 2000})
        self.assertNotIn("$0 bills", one["line"])
        self.assertEqual((one["spent"], one["left"]), (300, 1700))
        # the engine never reads this mode without the month's schedule
        direct = budget.month_status(self.conn, dt.date(2026, 2, 20),
                                     historical=True)
        self.assertEqual(direct["one_number"]["legs"]["bills"], 1500)

    def past_day_and_lens(self, closed_as, now):
        """February closes under `closed_as` with the rent paid and $1,700
        of everyday spending, the household then budgets `now`; returns
        Today for 02/27 and February's Month lens, read in March."""
        household(self.conn, mode=closed_as)
        add_txn(self.conn, dt.date(2026, 2, 6), 1500.0, "MAPLE RENTALS",
                primary="RENT_AND_UTILITIES", account="chk")
        add_txn(self.conn, dt.date(2026, 2, 10), 1700.0, "PINE OUTFITTERS")
        freeze_month(self.conn, 2026, 2)
        with budget.config_txn(self.conn) as cfg:
            if now == "one_number":
                cfg["budget_mode"] = "one_number"
            else:
                cfg.pop("budget_mode")
        noon = dt.datetime.combine(TODAY, dt.time(12))
        with mock.patch("oikonome.localtime.now_local", return_value=noon):
            day = report.gather(self.conn, dt.date(2026, 2, 27), live=False)
            self.assertTrue(report.build(day)[0])
        return day, lenses.month_summary(self.conn, 2026, 2, today=TODAY)

    def test_a_past_day_reads_a_month_closed_by_category_as_the_lens_does(
            self):
        """A month frozen by category and over stays over on its own days
        after the household moves to one number: the past day and the
        Month lens are one reading."""
        day, feb = self.past_day_and_lens("categories", "one_number")
        self.assertEqual(feb["verdict"], "OVER BUDGET")
        self.assertEqual(day["verdict"], feb["verdict"])
        self.assertEqual(day["budget_mode"], feb["budget_mode"])
        self.assertEqual(day["budget_mode"], "categories")
        self.assertIsNone(day.get("one_number"))
        self.assertEqual(
            (day["variable"]["actual"], day["variable"]["expected"]),
            (feb["variable_actual"], feb["variable_budget"]))
        self.assertEqual(day["today"], dt.date(2026, 2, 27))

    def test_a_past_day_reads_a_month_closed_on_one_number_as_the_lens_does(
            self):
        """…and a month frozen on one number keeps its one number, with
        the rent a bill, after the household goes back to categories."""
        day, feb = self.past_day_and_lens("one_number", "categories")
        self.assertEqual(feb["verdict"], "ON BUDGET")
        self.assertEqual(day["verdict"], feb["verdict"])
        self.assertEqual(day["budget_mode"], "one_number")
        one = day["one_number"]
        self.assertEqual(one["legs"], {"income": 4000, "bills": 1500,
                                       "saved": 500, "allowed": 2000})
        self.assertEqual((one["spent"], one["left"]), (1700, 300))
        self.assertEqual(
            (day["variable"]["actual"], day["variable"]["expected"]),
            (feb["variable_actual"], feb["variable_budget"]))
        # a month that is over has no day in progress and no paycheck
        # still to come
        self.assertIsNone(one["day_line"])

    def test_with_no_income_the_mail_asks_and_does_not_judge(self):
        household(self.conn, income=0.0, history=False)
        st = report.gather(self.conn, TODAY)
        self.assertEqual(st["one_number"]["state"], "no_income")
        subject = report.build(st)[0]
        self.assertTrue(subject.startswith("⚪ Add your paycheck"), subject)
        for mark in ("🟢", "🔴", ". —"):
            self.assertNotIn(mark, subject)
        sms = render.short_daily(st)
        self.assertNotIn("..", sms)
        self.assertIn("left to spend.", sms)

    def test_with_no_income_the_mails_ask_is_not_in_a_verdicts_colour(self):
        """The ask stands where the verdict's sentence would, but it judges
        nothing: drawn in the on-budget green (or the over red) it would
        read as a verdict on a month nobody has measured. The subject
        already carries a neutral mark for the same reason."""
        import re
        household(self.conn, income=0.0, history=False)
        st = report.gather(self.conn, TODAY)
        ask = st["one_number"]["headline"]
        self.assertTrue(ask.startswith("Add your paycheck"), ask)
        for kwargs in ({}, {"summary": True}, {"face": "light"}):
            html = report.build(st, **kwargs)[2]
            m = re.search(r'<span style="([^"]*)">Add your paycheck', html)
            self.assertIsNotNone(m, kwargs)
            self.assertNotIn("color:", m.group(1), kwargs)
        # a month that has its income keeps the verdict's colour
        self.conn.execute("DELETE FROM transactions")
        household(self.conn)
        st = report.gather(self.conn, TODAY)
        html = report.build(st)[2]
        m = re.search(r'<span style="([^"]*)">'
                      + re.escape(st["one_number"]["headline"]), html)
        self.assertIsNotNone(m)
        self.assertIn("color:", m.group(1))

    def test_a_month_from_before_the_budget_shows_no_number(self):
        """A closed month no budget stood behind is read without bills: a
        one-number household must not be shown "income less $0 bills" as
        that month's budget."""
        household(self.conn)
        add_txn(self.conn, dt.date(2026, 1, 12), 700.0, "PINE OUTFITTERS")
        d = lenses.month_summary(self.conn, 2026, 1, today=TODAY)
        self.assertIsNone(d["verdict"])
        self.assertEqual(d["budget_mode"], "categories")
        self.assertEqual(d["variable_budget"], d["variable_actual"])
        self.assertEqual(d["remaining"], 0.0)


class OneRowEverywhere(Base):
    def test_the_money_map_shows_one_row_on_today_month_and_year_in_one_number_mode(
            self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=7), 90.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, TODAY.replace(day=8), 40.0, "PINE PET SUPPLY")
        st = report.gather(self.conn, TODAY)
        today_rows, _ = todayview.today_map(st)
        month = lenses.month_summary(self.conn, TODAY.year, TODAY.month,
                                     today=TODAY)
        year = lenses.year_summary(self.conn, TODAY.year, today=TODAY)
        for name, rows in (("today", today_rows),
                           ("month", month["plan_rows"]),
                           ("year", year["plan_rows"])):
            with self.subTest(name):
                judged = [r for r in rows if r["judged"]]
                self.assertEqual([r["label"] for r in judged],
                                 ["Everything else"])
                self.assertEqual(judged[0]["actual"], 130.0)
                self.assertEqual(judged[0]["budget"], 2000.0)
                self.assertIn("bucket=variable", judged[0]["to"])
                labels = [r["label"] for r in rows]
                self.assertNotIn("Food", labels)
                self.assertNotIn("Pets", labels)
                self.assertNotIn("Excess cash", labels)
                self.assertIn("Bills", labels)
                self.assertIn("Savings / Investment", labels)
        # the Year's running cell is Today's verdict, not a projection
        cell = next(c for c in year["cells"] if c["m"] == TODAY.month)
        self.assertEqual((cell["verdict"], cell["variance"]),
                         (st["verdict"], round(st["variance"], 2)))
        # the Month hero never says "pace" or "tolerance" in this mode
        words = month["variance_text"]["text"]
        self.assertEqual(words, "$1,870 under budget so far")
        self.assertIsNone(month["projection"])

    def test_spent_by_person_adds_up_to_the_one_total(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=7), 90.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, TODAY.replace(day=8), 40.0, "PINE PET SUPPLY")
        st = status(self.conn)
        rows, amount, label = budget.bucket_rows(st, "variable")
        self.assertEqual((round(amount, 2), label), (130.0,
                                                     "Everything else"))
        self.assertEqual(round(sum(r["amount"] for r in rows), 2),
                         round(st["variable_actual"], 2))
        led = budget.bucket_ledger(st, "variable")
        self.assertEqual((led["amount"], len(led["txn_ids"])), (130.0, 2))

    def test_the_link_an_older_client_builds_lists_what_its_tile_counted(
            self):
        """A client from before the one number draws the pool in its
        "Everything else" tile and builds that tile's link itself, to the
        "other" bucket: in a one-number month that name answers with the
        whole pool, the food rows included, so the rows add up to the
        tile."""
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=7), 90.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, TODAY.replace(day=8), 40.0, "PINE PET SUPPLY")
        st = report.gather(self.conn, TODAY)
        allow = todayview.allowances(st)[0]
        self.assertEqual(allow["other"]["month_spent"], 130.0)
        led = budget.bucket_ledger(st, "other")
        self.assertEqual((led["label"], led["amount"], len(led["txn_ids"])),
                         ("Everything else", allow["other"]["month_spent"],
                          2))
        self.assertEqual(sorted(led["txn_ids"]),
                         sorted(budget.bucket_ledger(st, "variable")
                                ["txn_ids"]))
        # by category the name is still the category's own rows
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
        led = budget.bucket_ledger(status(self.conn), "other")
        self.assertEqual(len(led["txn_ids"]), 0)


class EverySurfaceSaysTheSameNumber(Base):
    def test_mail_sms_widget_and_page_print_the_same_one_number(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=7), 90.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        add_txn(self.conn, TODAY.replace(day=8), 40.0, "JUNIPER BISTRO",
                primary="FOOD_AND_DRINK")
        st = report.gather(self.conn, TODAY)
        headline = "$1,870 of $2,000 left this month"
        day_line = "$133 a day for the 14 days left"
        self.assertEqual(st["one_number"]["headline"], headline)
        subject, plain, html = report.build(st)[:3]
        self.assertIn(headline, subject)
        self.assertIn(headline, plain)
        self.assertIn(day_line, plain)
        self.assertIn(headline, html)
        self.assertIn(day_line, html)
        self.assertIn("$2,000 for everything else", plain)
        self.assertIn("$2,000 for everything else", html)
        _s, sum_plain, sum_html = report.build(st, summary=True)[:3]
        self.assertIn(headline, sum_plain)
        self.assertIn(headline, sum_html)
        sms = render.short_daily(st)
        self.assertIn(headline, sms)
        self.assertIn(day_line, sms)
        push = render.push_daily(st)
        self.assertTrue(push.startswith(headline), push)
        # the widget's face
        face = todayview.hero_face(st)
        self.assertEqual(face["pace_line"], headline)
        self.assertEqual(face["simple"]["chips"], [])
        # no surface names a category budget
        for text in (subject, plain, html, sum_plain, sum_html, sms, push):
            self.assertNotIn("Food", text)
            self.assertNotIn("Pets", text)
            self.assertNotIn("on pace", text)
            self.assertNotIn("planned excess", text)
        # the monthly report card and its SMS, for the month once closed
        d = lenses.month_summary(self.conn, TODAY.year, TODAY.month,
                                 today=TODAY)
        self.assertEqual((d["variable_actual"], d["variable_budget"]),
                         (130.0, 2000.0))
        self.assertEqual(render.short_monthly(d, "March"),
                         "Oikonome, March: spent $130 of $2,000.\n"
                         "Total out $1,630.")

    def test_over_reads_over_by_on_every_surface(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 2130.0, "PINE OUTFITTERS")
        st = report.gather(self.conn, TODAY)
        subject, plain, html = report.build(st)[:3]
        for text in (subject, plain, html, render.short_daily(st),
                     render.push_daily(st)):
            self.assertIn("Over by $130 this month", text)
            self.assertNotIn("Food", text)
            self.assertNotIn("more than planned", text)
        self.assertEqual(st["sweep_available"], None)


if __name__ == "__main__":
    unittest.main()


class TheOneRowIsJudgedWhole(Base):
    def test_the_one_row_says_left_or_over_never_a_pace(self):
        """$1,500 of the $2,000 spent by the 9th is far ahead of any pace
        and still inside the number: the row says "$500 left" on Today,
        on the Budget page's bars, in both mails and to an older phone —
        never "under pace", "over pace" or a pace tick."""
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 1500.0, "PINE OUTFITTERS")
        st = report.gather(self.conn, TODAY)
        rows, total = todayview.today_map(st)
        row = next(r for r in rows if r["judged"])
        self.assertEqual(row["status"]["text"], "$500 left")
        self.assertEqual(row["status"]["kind"], "left")
        self.assertIsNone(row["status"]["vs_pace"])
        self.assertEqual(total["status"]["text"], "$500 left")
        self.assertEqual((row["expected"], row["budget"]), (2000.0, 2000.0))
        sent = todayview.sent_plan_rows(rows)
        self.assertNotIn("absolute", sent[0])
        self.assertEqual(sent[0]["status"]["text"], "$500 left")
        _s, plain, html = report.build(st)[:3]
        self.assertIn("Everyday spending $1,500 / $2,000 — $500 left", plain)
        for text in (plain, html):
            self.assertNotIn("under pace", text)
            self.assertNotIn("over pace", text)
            self.assertNotIn("today's pace", text)
        mp = todayview.money_map(st)
        self.assertTrue(all(r["pace_pct"] is None
                            for r in mp["rows"] if r["judged"]))
        self.assertIsNone(mp["hero"]["pace_pct"])
        month = lenses.month_summary(self.conn, TODAY.year, TODAY.month,
                                     today=TODAY)
        self.assertEqual(next(r for r in month["plan_rows"]
                              if r["judged"])["status"]["text"], "$500 left")
        self.assertIsNone(month["pace_label"])
        self.assertEqual(month["pace_expected"], month["variable_budget"])
        # past the number: over by, in the same places
        add_txn(self.conn, TODAY.replace(day=10), 630.0, "BIRCH HARDWARE")
        st = report.gather(self.conn, TODAY)
        rows, _total = todayview.today_map(st)
        self.assertEqual(next(r for r in rows if r["judged"])
                         ["status"]["text"], "over by $130")
        _s, plain, html = report.build(st)[:3]
        self.assertIn("Everyday spending $2,130 / $2,000 — over by $130",
                      plain)
        self.assertNotIn("pace", plain.split("Monthly budget:")[1]
                         .split("\n\n")[0])

    def test_by_category_the_rows_are_still_judged_on_pace(self):
        household(self.conn, mode="categories")
        add_txn(self.conn, TODAY.replace(day=9), 100.0, "PINE OUTFITTERS")
        rows, _total = todayview.today_map(report.gather(self.conn, TODAY))
        self.assertTrue(any("plan" in r["status"]["text"]
                            for r in rows if r["judged"] and r["status"]))


class ADayIsOneFigure(Base):
    def test_the_per_day_line_is_todays_allowance_as_the_widget_hands_it_out(
            self):
        """With money spent today, "a day" on the line is the allowance
        the day began with — the figure "left today" is counted down from
        — not a second per-day worked out after today's spending."""
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 250.0, "PINE OUTFITTERS")
        add_txn(self.conn, TODAY, 60.0, "ALDER GROCERY",
                primary="FOOD_AND_DRINK")
        st = report.gather(self.conn, TODAY)
        one = st["one_number"]
        allow = todayview.allowances(st)[0]["other"]
        self.assertEqual(one["per_day"], 125)          # 1,750 over 14 days
        self.assertEqual(one["per_day"], allow["today_allowance_dollars"])
        self.assertEqual(one["day_line"], "$125 a day for the 14 days left")
        self.assertEqual(round(allow["left_today"], 2), 65.0)
        face = todayview.hero_face(st)
        self.assertEqual(face["simple"]["left_today"],
                         allow["left_dollars"])

    def test_the_daily_mail_has_no_left_today_block_in_one_number_mode(self):
        household(self.conn)
        add_txn(self.conn, TODAY.replace(day=9), 250.0, "PINE OUTFITTERS")
        st = report.gather(self.conn, TODAY)
        for summary in (False, True):
            _s, plain, html = report.build(st, summary=summary)[:3]
            for text in (plain, html):
                self.assertNotIn("LEFT TO SPEND TODAY", text.upper())
                self.assertNotIn("daily raised", text)
                self.assertNotIn("daily reduced", text)
                self.assertIn("a day for the 14 days left", text)


class BillsLegAndGates(Base):
    def test_a_fee_dated_here_on_a_bill_homed_elsewhere_is_in_the_bills_leg(
            self):
        """A late fee posted this month on a bill paid in another month is
        a bill's cost this month: it is no row of everyday spending, so it
        must be in the bills leg, once."""
        def here(r):
            return r["date"].month == 3
        fee = {"amount": 25.0, "date": dt.date(2026, 3, 2)}
        paid_feb = {"due": dt.date(2026, 3, 1), "floored": False,
                    "planned": 1500.0, "bill": {"payee": "Maple Rentals"},
                    "txn": {"amount": 1500.0, "date": dt.date(2026, 2, 27)},
                    "companions": [fee]}
        paid_here = {"due": dt.date(2026, 3, 10), "floored": False,
                     "planned": 100.0, "bill": {"payee": "Cedar Power"},
                     "txn": {"amount": 110.0, "date": dt.date(2026, 3, 10)},
                     "companions": [{"amount": 5.0,
                                     "date": dt.date(2026, 3, 11)}]}
        # the pass hands the first bill's fee over as settled (homed in Feb)
        got = budget.one_number_bills([paid_feb, paid_here], [], 2026, 3,
                                      here, 25.0)
        self.assertEqual(got, 1500.0 + 25.0 + 110.0 + 5.0)
        self.assertEqual(budget.one_number_bills([paid_here], [], 2026, 3,
                                                 here), 115.0)

    def test_the_mail_keeps_coming_with_the_ask_when_the_income_is_removed(
            self):
        household(self.conn)
        self.assertTrue(budget.plan_chosen(self.conn))
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budgeted_income_monthly")
        self.assertFalse(budget.budgets_set(self.conn))
        self.assertTrue(budget.plan_chosen(self.conn))
        st = report.gather(self.conn, TODAY)
        subject, plain, html = report.build(st)[:3]
        for text in (subject, plain, html):
            self.assertIn("Add your paycheck under Bills &", text)
        # by category, no budget is still no mail
        with budget.config_txn(self.conn) as cfg:
            cfg.pop("budget_mode")
            cfg.update(food_monthly=0, other_monthly=0, custom_buckets=[])
        self.assertFalse(budget.plan_chosen(self.conn))

    def test_a_typed_income_answers_has_a_budget_without_reading_the_schedule(
            self):
        household(self.conn)
        with mock.patch.object(budget, "standing_income",
                               side_effect=AssertionError("not needed")):
            self.assertTrue(budget.budgets_set(self.conn))
