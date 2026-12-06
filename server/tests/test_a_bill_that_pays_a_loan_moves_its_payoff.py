"""A bill that pays a loan faster than its minimum moves the payoff.

What breaks if these fail: a household paying its car loan every two
weeks is told the loan ends months later, and costs more interest, than
it will; or a bill that merely names a loan lowers its payment, counts a
mortgage's escrow as principal, or keeps counting once paused, archived
or pointed at an account that is not an open loan here
(specs/debt-plan.md, "A bill that pays a loan faster is believed").
"""

import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import bills, debt
from oikonome.sync import export, restore

from .util import TODAY, _ensure_db, make_db, seed_accounts, write_config
from .util import add_bill as _add_bill


def add_bill(conn, payee, amount, **kw):
    """A bill that is already paying: its last payment a month back, so its
    first occurrence is not still ahead (those are left out of the plan)."""
    kw.setdefault("last_seen", TODAY - dt.timedelta(days=30))
    return _add_bill(conn, payee, amount, **kw)

PLAN = {"method": "avalanche", "extra_monthly": 0,
        "debts": {"auto": {"apr": 6.0, "min_payment": 300.0}}}


def _loan(conn, aid="auto", *, name="Example Auto Loan", subtype="auto",
          balance=12_000.0, kind="loan"):
    conn.execute(
        "INSERT INTO accounts (id,item_id,name,type,subtype,balance_current)"
        " VALUES (%s,'it1',%s,%s,%s,%s)", (aid, name, kind, subtype, balance))


def _link(conn, payee, aid="auto", part="whole"):
    """Link the bill to the loan, stating its loan part: by default the
    bill's whole amount (a car loan carries no escrow)."""
    if part == "whole":
        part = abs(conn.execute("SELECT amount FROM bills WHERE payee = %s",
                                (payee,)).fetchone()["amount"])
    bills.set_loan_link(conn, payee, aid, part)


def _setup(conn, **cfg):
    conn.execute("UPDATE accounts SET balance_current = 0 WHERE id = 'card'")
    _loan(conn)
    write_config(conn, debt_plan=PLAN, **cfg)


def _row(conn, aid="auto"):
    r = debt.build(conn, TODAY)
    return r, next(d for d in r["debts"] if d["id"] == aid)


class ALinkedBillPaysTheLoan(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_a_biweekly_bill_above_the_minimum_shortens_the_payoff(self):
        before, _ = _row(self.conn)
        add_bill(self.conn, "Example Auto", 180.0, frequency="WEEKLY",
                 interval=2, next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        after, d = _row(self.conn)
        monthly = bills._monthly(180.0, "WEEKLY", 2)
        self.assertEqual((d["min_payment"], d["payment"], d["payment_source"]),
                         (300.0, round(monthly, 2), "bills"))
        self.assertEqual(d["payment_from"],
                         "from your Example Auto bill, $180 of each payment, "
                         "every 2 weeks")
        self.assertLess(after["plan"]["months"], before["plan"]["months"])
        self.assertLess(after["plan"]["total_interest"],
                        before["plan"]["total_interest"])
        # the minimums-only baseline is "keep paying what you pay now"
        # the minimums-only baseline is exactly that: the bill's pace is
        # part of what the plan saves against it
        self.assertEqual(after["minimums"], before["minimums"])
        self.assertGreater(after["saves_vs_minimums"],
                           before["saves_vs_minimums"] or 0)
        self.assertEqual(after["plan"]["monthly"], round(monthly, 2))

    def test_a_bill_smaller_than_the_minimum_changes_nothing(self):
        before, _ = _row(self.conn)
        add_bill(self.conn, "Example Auto", 40.0, frequency="WEEKLY",
                 interval=2, next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        after, d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"], d["payment_from"]),
                         (300.0, "minimum", None))
        self.assertEqual(after["plan"], before["plan"])

    def test_two_part_payments_naming_one_loan_add(self):
        # neither reaches the 300 payment alone and together they are
        # about it: one payment made in parts (which of several bills
        # count: test_two_bills_that_name_one_loan_count_once)
        add_bill(self.conn, "Example Auto", 200.0,
                 next_due=TODAY + dt.timedelta(days=3))
        add_bill(self.conn, "Example Auto Extra", 140.0,
                 next_due=TODAY + dt.timedelta(days=9))
        for p in ("Example Auto", "Example Auto Extra"):
            _link(self.conn, p)
        _, d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"]), (340.0, "bills"))
        self.assertEqual(d["payment_from"],
                         "from your Example Auto and Example Auto Extra bills")

    def test_a_link_with_no_stated_part_walks_the_minimum_and_asks(self):
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        bills.set_loan_link(self.conn, "Example Auto", "auto")
        _, d = _row(self.conn)
        self.assertEqual((d["payment"], d["payment_source"], d["payment_from"]),
                         (300.0, "minimum", None))
        self.assertEqual(d["payment_note"],
                         "say how much of your Example Auto bill goes to the "
                         "loan itself and the payoff will follow it")

    def test_a_part_above_the_bill_is_refused(self):
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        for part in (500.01, 0.0, -5.0, float("nan")):
            with self.subTest(part=part), self.assertRaises(ValueError):
                bills.set_loan_link(self.conn, "Example Auto", "auto", part)

    def test_a_paused_archived_or_ended_bill_is_ignored(self):
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        self.assertEqual(_row(self.conn)[1]["payment"], 500.0)
        # paused: budget-disabled
        write_config(self.conn, debt_plan=PLAN, disabled_bills=["Example Auto"])
        self.assertEqual(_row(self.conn)[1]["payment_source"], "minimum")
        write_config(self.conn, debt_plan=PLAN)
        # ended: its recurrence closed before today
        self.conn.execute(
            "UPDATE bills SET raw = jsonb_set(raw, '{recurrence,endOn}', "
            "to_jsonb(%s::text)) WHERE payee = 'Example Auto'",
            ((TODAY - dt.timedelta(days=1)).isoformat(),))
        self.assertEqual(_row(self.conn)[1]["payment_source"], "minimum")
        self.conn.execute(
            "UPDATE bills SET raw = raw #- '{recurrence,endOn}' "
            "WHERE payee = 'Example Auto'")
        self.assertEqual(_row(self.conn)[1]["payment_source"], "bills")
        # archived
        bills.archive_bill(self.conn, "Example Auto")
        self.assertEqual(_row(self.conn)[1]["payment_source"], "minimum")

    def test_a_bill_with_any_end_date_is_ignored(self):
        """A bill ending next year would be walked as paying for ever."""
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        self.conn.execute(
            "UPDATE bills SET raw = jsonb_set(raw, '{recurrence,endOn}', "
            "to_jsonb(%s::text)) WHERE payee = 'Example Auto'",
            ((TODAY + dt.timedelta(days=300)).isoformat(),))
        _, d = _row(self.conn)
        self.assertEqual((d["payment_source"], d["payment_from"]),
                         ("minimum", None))

    def test_a_bill_that_has_not_begun_is_ignored(self):
        _add_bill(self.conn, "Example Auto", 500.0,
                  next_due=TODAY + dt.timedelta(days=40))
        _link(self.conn, "Example Auto")
        _, d = _row(self.conn)
        self.assertEqual((d["payment_source"], d["payment_from"]),
                         ("minimum", None))

    def test_a_capped_bill_counts_what_the_budget_counts(self):
        """A weekly bill the household caps at one a month is one payment
        a month on the Debt page too."""
        from oikonome.engine import budget
        add_bill(self.conn, "Example Auto", 400.0, frequency="WEEKLY",
                 next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        write_config(self.conn, debt_plan=PLAN,
                     occurrence_caps={"Example Auto": 1})
        cfg = budget.load_config(self.conn)
        [b] = budget._recurring_bills(self.conn, caps=cfg["occurrence_caps"])
        expected = budget.evened_monthly_load([b], TODAY)
        _, d = _row(self.conn)
        self.assertAlmostEqual(d["payment"], expected, places=2)
        self.assertLess(d["payment"], bills._monthly(400.0, "WEEKLY", 1))

    def test_the_extra_on_top_of_a_bill_is_said_in_the_same_line(self):
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        self.assertEqual(
            debt.build(self.conn, TODAY)["paying_line"],
            "every minimum, and Example Auto Loan from your Example Auto "
            "bill, $500 of each payment, monthly")
        r = debt.build(self.conn, TODAY, extra=75)
        self.assertEqual(
            r["paying_line"],
            "every minimum, and Example Auto Loan from your Example Auto "
            "bill, $500 of each payment, monthly, plus your $75 extra")

    def test_a_cleared_link_walks_the_minimum_again(self):
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        _link(self.conn, "Example Auto")
        bills.set_loan_link(self.conn, "Example Auto", None)
        self.assertEqual(_row(self.conn)[1]["payment_source"], "minimum")


class OnlyAnOpenLoanHereMayBeNamed(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        _loan(self.conn, "shut", name="Old Loan", balance=900.0)
        self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = 'shut'")
        self.other = make_db()
        _loan(self.other, "theirs", name="Their Loan")

    def tearDown(self):
        self.conn.close()
        self.other.close()

    def test_the_write_refuses_a_closed_foreign_or_non_loan_account(self):
        for aid in ("shut", "theirs", "card", "chk", "nope"):
            with self.subTest(aid=aid), self.assertRaises(ValueError):
                bills.set_loan_link(self.conn, "Example Auto", aid)

    def test_income_never_pays_down_a_loan(self):
        add_bill(self.conn, "Example Payroll", 900.0, income=True,
                 next_due=TODAY + dt.timedelta(days=3))
        with self.assertRaises(ValueError):
            bills.set_loan_link(self.conn, "Example Payroll", "auto")

    def test_a_stored_link_to_such_an_account_reads_as_none(self):
        for aid in ("shut", "theirs", "card", "nope"):
            with self.subTest(aid=aid):
                self.conn.execute(
                    "UPDATE bills SET raw = jsonb_set(raw, '{loan_account_id}',"
                    " to_jsonb(%s::text)) WHERE payee = 'Example Auto'", (aid,))
                r, d = _row(self.conn)
                self.assertEqual(d["payment_source"], "minimum")
                self.assertTrue(all(x["payment_source"] == "minimum"
                                    for x in r["debts"]))
        # a value that is not an id at all
        self.conn.execute(
            "UPDATE bills SET raw = jsonb_set(raw, '{loan_account_id}', "
            "'7'::jsonb) WHERE payee = 'Example Auto'")
        self.assertEqual(_row(self.conn)[1]["payment_source"], "minimum")

    def test_a_loan_that_closes_after_the_link_reads_as_none(self):
        _link(self.conn, "Example Auto")
        self.assertEqual(_row(self.conn)[1]["payment_source"], "bills")
        self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = 'auto'")
        self.assertEqual(debt.linked_bills(self.conn, {}, TODAY), {})


class AMortgageWalksOnlyWhatTheHouseholdSaysGoesToIt(unittest.TestCase):
    """Nothing in the data separates a mortgage payment's principal and
    interest from its escrow, so nothing is inferred: the household's
    stated loan part is the only figure the walk takes from a bill."""

    def setUp(self):
        self.conn = make_db()
        self.conn.execute("UPDATE accounts SET balance_current = 0 "
                          "WHERE id = 'card'")
        _loan(self.conn, "home", name="Example Home Loan", subtype="mortgage",
              balance=150_000.0)
        # a servicer reporting principal and interest only
        self.conn.execute(
            "INSERT INTO liabilities (account_id, raw) VALUES ('home', %s)",
            (bills.jsonb({"next_monthly_payment": 1_000.0}),))
        write_config(self.conn, debt_plan={
            "method": "avalanche", "extra_monthly": 0,
            "debts": {"home": {"apr": 5.0}}})
        # every two weeks: 700, of which escrow is part
        add_bill(self.conn, "Example Home Loan", 700.0, frequency="WEEKLY",
                 interval=2, next_due=TODAY + dt.timedelta(days=3))

    def tearDown(self):
        self.conn.close()

    def test_no_stated_part_walks_the_minimum_and_says_why(self):
        before, _ = _row(self.conn, "home")
        bills.set_loan_link(self.conn, "Example Home Loan", "home")
        r, d = _row(self.conn, "home")
        self.assertEqual((d["payment"], d["payment_source"]),
                         (d["min_payment"], "minimum"))
        self.assertEqual(r["plan"], before["plan"])
        self.assertEqual(
            d["payment_note"],
            "say how much of your Example Home Loan bill goes to the loan "
            "itself and the payoff will follow it")

    def test_a_stated_part_is_all_the_walk_takes(self):
        _link(self.conn, "Example Home Loan", "home", 500.0)
        _, d = _row(self.conn, "home")
        per_month = bills._monthly(1.0, "WEEKLY", 2)
        self.assertAlmostEqual(d["payment"], 500.0 * per_month, places=2)
        self.assertEqual(d["payment_source"], "bills")
        self.assertIsNone(d["payment_note"])

    def test_a_part_well_above_the_minimum_is_used_and_questioned(self):
        # 1.25x the minimum: a whole bill with its escrow in is usually
        # well under 1.5x, so the question starts above 1.15x
        _link(self.conn, "Example Home Loan", "home", 577.0)
        _, d = _row(self.conn, "home")
        self.assertAlmostEqual(d["payment"],
                               577.0 * bills._monthly(1.0, "WEEKLY", 2),
                               places=2)
        self.assertEqual(d["payment_note"],
                         "this is well above the minimum — check that it "
                         "leaves out escrow")

    def test_a_mortgage_the_feed_calls_other_is_not_guessed_either(self):
        self.conn.execute("UPDATE accounts SET subtype = 'other' "
                          "WHERE id = 'home'")
        before, _ = _row(self.conn, "home")
        bills.set_loan_link(self.conn, "Example Home Loan", "home")
        after, d = _row(self.conn, "home")
        self.assertEqual(d["payment_source"], "minimum")
        self.assertEqual(after["plan"], before["plan"])


class TheEditorOffersAPartOnlyWhereNoEscrowCanHide(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)

    def tearDown(self):
        self.conn.close()

    def _prefill(self, aid="auto", amount=500.0):
        from oikonome.engine import budget
        loan = next(c for c in bills.loan_choices(self.conn) if c["id"] == aid)
        return debt.loan_part_prefill(self.conn, budget.load_config(self.conn),
                                      loan, amount)

    def test_a_car_loan_whose_minimum_fits_the_bill_is_offered_the_bill(self):
        self.assertEqual(self._prefill(amount=500.0), 500.0)

    def test_a_minimum_above_the_bill_offers_nothing(self):
        self.assertIsNone(self._prefill(amount=250.0))

    def test_no_known_minimum_offers_nothing(self):
        write_config(self.conn, debt_plan={"method": "avalanche",
                                           "extra_monthly": 0, "debts": {}})
        self.assertIsNone(self._prefill())

    def test_one_of_two_loans_of_a_kind_starts_empty(self):
        """One servicer bill often pays two student loans: the whole bill
        is neither one's part."""
        _loan(self.conn, "auto2", name="Example Second Auto Loan")
        self.assertIsNone(self._prefill())

    def test_a_mortgage_or_unknown_kind_starts_empty(self):
        for sub in ("mortgage", "home equity", None, "other"):
            with self.subTest(subtype=sub):
                self.conn.execute("UPDATE accounts SET subtype = %s "
                                  "WHERE id = 'auto'", (sub,))
                self.assertIsNone(self._prefill())


class AMortgageBillIsOfferedItsPartLessTheReportedEscrow(unittest.TestCase):
    """A servicer reporting more than principal and interest tells us the
    escrow it collects; a monthly bill at least that payment is offered
    the bill less that escrow as a SUGGESTION. It is never walked until
    the household saves it (specs/debt-plan.md, "Prefill")."""

    # invented: a 30-year loan of 320,000 at 5.5% pays about 1,817 a
    # month in principal and interest; the servicer reports 2,350
    RAW = {"next_monthly_payment": 2_350.0,
           "interest_rate": {"percentage": 5.5},
           "origination_principal_amount": 320_000.0,
           "origination_date": "2020-04-01", "loan_term": "30 year",
           "maturity_date": "2050-04-01"}
    BALANCE = 286_000.0    # about where its schedule stands today

    def setUp(self):
        self.conn = make_db()
        self.conn.execute("UPDATE accounts SET balance_current = 0 "
                          "WHERE id = 'card'")
        _loan(self.conn, "home", name="Example Home Loan", subtype="mortgage",
              balance=self.BALANCE)
        self.conn.execute(
            "INSERT INTO liabilities (account_id, raw) VALUES ('home', %s)",
            (bills.jsonb(self.RAW),))
        write_config(self.conn, debt_plan={"method": "avalanche",
                                           "extra_monthly": 0, "debts": {}})
        add_bill(self.conn, "Example Home Loan", 2_650.0,
                 next_due=TODAY + dt.timedelta(days=3))
        # the contract payment: the original principal over the original
        # term
        self.pi = debt._up_to_cent(debt.amortized_payment(320_000.0, 5.5,
                                                          360))

    def tearDown(self):
        self.conn.close()

    def _prefill(self, payee="Example Home Loan", amount=None):
        from oikonome.engine import budget
        row = bills.get_bill(self.conn, payee)
        loan = next(c for c in bills.loan_choices(self.conn)
                    if c["id"] == "home")
        return debt.loan_part_prefill(
            self.conn, budget.load_config(self.conn), loan,
            abs(row["amount"]) if amount is None else amount,
            payee=payee, bill_raw=row["raw"], today=TODAY)

    def _reported(self, payment, **raw):
        self.conn.execute("UPDATE liabilities SET raw = %s "
                          "WHERE account_id = 'home'",
                          (bills.jsonb({**self.RAW,
                                        "next_monthly_payment": payment,
                                        **raw}),))

    def _raw(self, raw):
        self.conn.execute("UPDATE liabilities SET raw = %s "
                          "WHERE account_id = 'home'", (bills.jsonb(raw),))

    def _balance(self, bal):
        self.conn.execute("UPDATE accounts SET balance_current = %s "
                          "WHERE id = 'home'", (bal,))

    def test_mortgage_prefill_empty_when_the_term_is_unknown(self):
        """Only the original principal sent: reading it as 30 years would
        halve a 15-year loan's principal and interest and offer the
        difference as escrow."""
        # invented: 15 years of 300,000 at 5.0% is about 2,372 a month
        pi15 = debt._up_to_cent(debt.amortized_payment(300_000.0, 5.0, 180))
        self._balance(236_000.0)    # about where its schedule stands
        self._raw({"next_monthly_payment": round(pi15 + 450.0, 2),
                   "interest_rate": {"percentage": 5.0},
                   "origination_principal_amount": 300_000.0})
        self.assertIsNone(self._prefill(amount=2_900.0))
        # the same loan with its term sent is offered the bill less 450
        self._raw({"next_monthly_payment": round(pi15 + 450.0, 2),
                   "interest_rate": {"percentage": 5.0},
                   "origination_principal_amount": 300_000.0,
                   "origination_date": "2022-04-01", "loan_term": "15 year",
                   "maturity_date": "2037-04-01"})
        self.assertAlmostEqual(self._prefill(amount=2_900.0), 2_450.0,
                               places=2)

    def test_mortgage_prefill_empty_for_a_loan_paid_ahead_recast_or_with_a_moved_rate(self):
        """Today's balance needing less than the note's payment cannot be
        told apart: paid ahead (the note still collects 1,817), recast
        after a lump sum (it now collects less), or a rate that moved.
        Offering the contract figure would count escrow as loan."""
        with self.subTest("paid ahead"):
            self._balance(250_000.0)
            self.assertIsNone(self._prefill())
        with self.subTest("recast after a lump sum"):
            self._balance(226_000.0)
            self.assertIsNone(self._prefill())
        self._balance(self.BALANCE)
        with self.subTest("a rate that rose"):
            self._reported(2_650.0, interest_rate={"percentage": 7.0})
            self.assertIsNone(self._prefill())

    def test_mortgage_prefill_empty_when_the_balance_is_behind_its_schedule(self):
        """Today's balance needing more than the contract payment (behind,
        or a rate that moved): which figure is right cannot be told."""
        self._balance(300_000.0)
        self.assertIsNone(self._prefill())

    def test_mortgage_prefill_removes_the_reported_escrow(self):
        escrow = 2_350.0 - self.pi
        self.assertGreater(escrow, 500)
        self.assertEqual(self._prefill(), round(2_650.0 - escrow, 2))

    def test_mortgage_prefill_empty_when_reported_equals_principal_and_interest(self):
        self._reported(self.pi)
        self.assertIsNone(self._prefill())
        # within a dollar is rounding, not escrow
        self._reported(round(self.pi + 0.75, 2))
        self.assertIsNone(self._prefill())

    def test_mortgage_prefill_empty_when_bill_below_reported(self):
        self.assertIsNone(self._prefill(amount=2_300.0))

    def test_mortgage_prefill_empty_when_the_household_typed_the_payment(self):
        write_config(self.conn, debt_plan={
            "method": "avalanche", "extra_monthly": 0,
            "debts": {"home": {"min_payment": 1_900.0}}})
        self.assertIsNone(self._prefill())

    def test_mortgage_prefill_empty_without_a_rate_a_cadence_or_one_bill(self):
        with self.subTest("no rate: principal and interest unknown"):
            self._reported(2_350.0)
            self.conn.execute(
                "UPDATE liabilities SET raw = raw - 'interest_rate' "
                "WHERE account_id = 'home'")
            self.assertIsNone(self._prefill())
            self._reported(2_350.0)
        with self.subTest("no payment reported"):
            self._reported(0)
            self.assertIsNone(self._prefill())
            self._reported(2_350.0)
        with self.subTest("a stale report"):
            self.conn.execute(
                "UPDATE liabilities SET as_of = %s WHERE account_id = 'home'",
                (dt.datetime.combine(TODAY - dt.timedelta(days=90),
                                     dt.time(), dt.timezone.utc),))
            self.assertIsNone(self._prefill())
            self.conn.execute("UPDATE liabilities SET as_of = now() "
                              "WHERE account_id = 'home'")
        for name, kw in (("every two weeks", {"frequency": "WEEKLY",
                                              "interval": 2}),
                         ("weekly", {"frequency": "WEEKLY"}),
                         ("twice a month", {"by_month_day": [1, 15]})):
            with self.subTest(f"a bill paid {name}"):
                add_bill(self.conn, f"Example Home {name}", 2_650.0,
                         next_due=TODAY + dt.timedelta(days=5), **kw)
                self.assertIsNone(self._prefill(f"Example Home {name}"))
        with self.subTest("another bill already pays this loan"):
            add_bill(self.conn, "Example Home Escrow", 400.0,
                     next_due=TODAY + dt.timedelta(days=7))
            bills.set_loan_link(self.conn, "Example Home Escrow", "home")
            self.assertIsNone(self._prefill())
        with self.subTest("an older caller that names no bill"):
            from oikonome.engine import budget
            loan = next(c for c in bills.loan_choices(self.conn)
                        if c["id"] == "home")
            self.assertIsNone(debt.loan_part_prefill(
                self.conn, budget.load_config(self.conn), loan, 2_650.0))

    def test_prefill_moves_no_payoff_until_saved(self):
        before, _ = _row(self.conn, "home")
        offered = self._prefill()
        self.assertIsNotNone(offered)
        # the editor links the loan; the person never touched the part box
        bills.set_loan_link(self.conn, "Example Home Loan", "home")
        after, d = _row(self.conn, "home")
        self.assertEqual((d["payment"], d["payment_source"]),
                         (d["min_payment"], "minimum"))
        self.assertEqual(after["plan"], before["plan"])
        self.assertIsNone(bills.loan_part_of(
            bills.get_bill(self.conn, "Example Home Loan")["raw"]))
        # a save of another field sends no loan part: still nothing moves
        add_bill(self.conn, "Example Home Loan", 2_650.0,
                 next_due=TODAY + dt.timedelta(days=4))
        self.assertIsNone(bills.loan_part_of(
            bills.get_bill(self.conn, "Example Home Loan")["raw"]))
        self.assertEqual(_row(self.conn, "home")[0]["plan"], before["plan"])
        # saved, it is the household's statement and the walk follows it
        _link(self.conn, "Example Home Loan", "home", offered)
        _, d = _row(self.conn, "home")
        self.assertEqual((d["payment"], d["payment_source"]),
                         (offered, "bills"))


class TheLinkTravelsWithTheBill(unittest.TestCase):
    def test_export_and_restore_keep_the_link(self):
        src, dest = make_db(), make_db()
        try:
            _setup(src)
            add_bill(src, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            _link(src, "Example Auto")
            restore.restore_zip(dest, export.build_zip(src))
            raw = dest.execute("SELECT raw FROM bills WHERE payee = "
                               "'Example Auto'").fetchone()["raw"]
            self.assertEqual(bills.loan_link_of(raw), "auto")
            self.assertEqual(_row(dest)[1]["payment_source"], "bills")
        finally:
            src.close()
            dest.close()

    def test_a_restored_link_to_a_missing_account_reads_as_none(self):
        src, dest = make_db(), make_db()
        try:
            _setup(src)
            add_bill(src, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            _link(src, "Example Auto")
            # the archive carries the link, not the loan it names
            src.execute("DELETE FROM accounts WHERE id = 'auto'")
            data = export.build_zip(src)
            restore.restore_zip(dest, data)
            self.assertEqual(debt.linked_bills(dest, {}, TODAY), {})
        finally:
            src.close()
            dest.close()

    def test_an_edit_that_does_not_name_the_loan_keeps_it(self):
        conn = make_db()
        try:
            _setup(conn)
            add_bill(conn, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            _link(conn, "Example Auto")
            add_bill(conn, "Example Auto", 520.0)
            # the stated part is kept with the link: 500 of the 520
            self.assertEqual(_row(conn)[1]["payment"], 500.0)
        finally:
            conn.close()


class AMovedLoanKeepsItsBills(unittest.TestCase):
    def test_an_account_move_carries_the_link(self):
        from oikonome.sync import adopt
        conn = make_db()
        try:
            _setup(conn)
            add_bill(conn, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            _link(conn, "Example Auto")
            self.assertTrue(adopt._rewrite_account_id(conn, "auto",
                                                      "auto-2", "it1"))
            raw = conn.execute("SELECT raw FROM bills WHERE payee = "
                               "'Example Auto'").fetchone()["raw"]
            self.assertEqual(bills.loan_link_of(raw), "auto-2")
        finally:
            conn.close()

    def test_a_restore_renames_the_link_with_its_account(self):
        """An archive whose loan id carries a comma restores the account
        under the comma-free name; the bill's link follows it."""
        import csv
        import io
        import json
        import zipfile
        src, dest = make_db(), make_db()
        try:
            _setup(src)
            add_bill(src, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            _link(src, "Example Auto")
            zin = zipfile.ZipFile(io.BytesIO(export.build_zip(src)))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zout:
                for name in zin.namelist():
                    data = zin.read(name)
                    if name in ("accounts.csv", "bills.csv"):
                        rows = list(csv.DictReader(io.StringIO(data.decode())))
                        for r in rows:
                            if name == "accounts.csv" and r["id"] == "auto":
                                r["id"] = "auto,1"
                            if name == "bills.csv" and r.get("raw"):
                                raw = json.loads(r["raw"])
                                if raw.get("loan_account_id") == "auto":
                                    raw["loan_account_id"] = "auto,1"
                                    r["raw"] = json.dumps(raw)
                        out = io.StringIO()
                        w = csv.DictWriter(out, fieldnames=list(rows[0]))
                        w.writeheader()
                        w.writerows(rows)
                        data = out.getvalue().encode()
                    zout.writestr(name, data)
            restore.restore_zip(dest, buf.getvalue())
            raw = dest.execute("SELECT raw FROM bills WHERE payee = "
                               "'Example Auto'").fetchone()["raw"]
            self.assertEqual(bills.loan_link_of(raw), "auto-1")
        finally:
            src.close()
            dest.close()


def _app_dsn():
    # the app role's DSN make_db connects with, for a second connection
    # to the same household
    from .util import TEST_DB
    return os.environ.get(
        "OIKONOME_TEST_DSN",
        f"postgresql://oikonome_app:apppass@127.0.0.1:5433/{TEST_DB}")


class ALinkSavedWhileItsLoanMoves(unittest.TestCase):
    """A reconnect or a restore-merge moving the loan's account while a
    bill's new link to it is being saved: the link either lands on the
    moved account or is refused, never left naming an id that is gone."""

    def setUp(self):
        self.conn = make_db()
        _setup(self.conn)
        add_bill(self.conn, "Example Auto", 500.0,
                 next_due=TODAY + dt.timedelta(days=3))
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        self.other = tenancy.tenant_connect(tid, _app_dsn())
        for c in (self.conn, self.other):
            c.execute("SET lock_timeout = '5s'")
            # session-level on a pooled connection: put back before the
            # close, or the next borrower's waits end after five seconds
            self.addCleanup(self._unbound_and_close, c)

    @staticmethod
    def _unbound_and_close(c):
        try:
            c.execute("RESET lock_timeout")
        finally:
            c.close()

    def _named(self):
        raw = self.conn.execute("SELECT raw FROM bills WHERE payee = "
                                "'Example Auto'").fetchone()["raw"]
        return bills.loan_link_of(raw)

    def test_a_link_to_a_loan_mid_move_is_refused(self):
        with self.other.transaction():
            self.other.execute(
                "SELECT 1 FROM accounts WHERE id = 'auto' FOR UPDATE")
            with self.assertRaises(ValueError):
                with self.conn.transaction():
                    bills.set_loan_link(self.conn, "Example Auto", "auto",
                                        500.0)
        self.assertIsNone(self._named())

    def test_a_move_after_the_link_waits_and_carries_it(self):
        import threading
        import time

        from oikonome.sync import adopt
        out = {}

        def move():
            try:
                out["moved"] = adopt._rewrite_account_id(
                    self.other, "auto", "auto-2", "it1")
            except Exception as e:              # noqa: BLE001
                out["error"] = e

        with self.conn.transaction():
            bills.set_loan_link(self.conn, "Example Auto", "auto", 500.0)
            t = threading.Thread(target=move)
            t.start()
            time.sleep(0.5)
        t.join(10)
        self.assertNotIn("error", out)
        self.assertTrue(out.get("moved"))
        self.assertEqual(self._named(), "auto-2")


class NoLinkNoChange(unittest.TestCase):
    def test_every_debt_without_a_link_walks_its_minimum(self):
        conn = make_db()
        try:
            _setup(conn)
            _loan(conn, "home", name="Example Home Loan", subtype="mortgage",
                  balance=90_000.0)
            add_bill(conn, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
            r = debt.build(conn, TODAY)
            for d in r["debts"]:
                self.assertEqual((d["payment"], d["payment_source"],
                                  d["payment_from"]),
                                 (d["min_payment"], "minimum", None))
            self.assertEqual(r["plan"]["monthly"],
                             round(sum(d["min_payment"] for d in r["debts"]), 2))
        finally:
            conn.close()


def _client() -> TestClient:
    os.environ["OIKONOME_DEV"] = "1"
    _ensure_db()
    import oikonome.web.app as appmod
    appmod.DEV_MODE = True
    from oikonome.web.app import app
    return TestClient(app)


class TheBillEditorSetsTheLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = _client()
        cls.client.post("/api/signup", data={
            "email": f"loan-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            _setup(conn)
            add_bill(conn, "Example Auto", 500.0,
                     next_due=TODAY + dt.timedelta(days=3))
        finally:
            conn.close()

    def _save(self, **body):
        return self.client.post("/api/bills/save", json={
            "payee": "Example Auto", "orig_payee": "Example Auto",
            "amount": 500, "cadence": "MONTHLY:1", **body})

    def _detail(self):
        return self.client.get("/api/bills/bill",
                               params={"payee": "Example Auto"}).json()

    def test_the_picker_lists_open_loans_and_the_save_sets_and_clears(self):
        d = self._detail()
        # another test in this class adds a second loan
        self.assertIn("auto", [c["id"] for c in d["loans"]])
        self.assertIsNone(d["loan_account_id"])
        self.assertEqual(self._save(loan_account_id="auto").status_code, 200)
        self.assertEqual(self._detail()["loan_account_id"], "auto")
        # a save that does not send the key keeps it
        self.assertEqual(self._save().status_code, 200)
        self.assertEqual(self._detail()["loan_account_id"], "auto")
        self.assertEqual(self._save(loan_account_id="").status_code, 200)
        self.assertIsNone(self._detail()["loan_account_id"])

    def test_the_part_is_saved_kept_by_an_older_client_and_cleared(self):
        self.assertEqual(self._save(loan_account_id="auto",
                                    loan_part="450").status_code, 200)
        self.assertEqual(self._detail()["loan_part"], 450.0)
        # an older client sends neither key: both are kept
        self.assertEqual(self._save().status_code, 200)
        d = self._detail()
        self.assertEqual((d["loan_account_id"], d["loan_part"]),
                         ("auto", 450.0))
        self.assertEqual(self._save(loan_account_id="auto",
                                    loan_part="").status_code, 200)
        self.assertIsNone(self._detail()["loan_part"])
        self.assertEqual(self._save(loan_account_id="auto",
                                    loan_part=450).status_code, 200)
        self.assertEqual(self._save(loan_account_id="").status_code, 200)
        self.assertIsNone(self._detail()["loan_part"])

    def test_a_save_of_another_field_never_states_a_part(self):
        self.assertEqual(self._save(loan_account_id="auto").status_code, 200)
        self.assertEqual(self._save(amount=510).status_code, 200)
        self.assertIsNone(self._detail()["loan_part"])
        self._save(amount=500, loan_account_id="")

    def test_naming_another_loan_without_a_part_drops_the_old_part(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            if not conn.execute("SELECT 1 FROM accounts WHERE id='boat'"
                                ).fetchone():
                _loan(conn, "boat", name="Example Boat Loan",
                      subtype="consumer")
        finally:
            conn.close()
        self.assertEqual(self._save(loan_account_id="auto",
                                    loan_part=450).status_code, 200)
        # the same loan without a part keeps it
        self.assertEqual(self._save(loan_account_id="auto").status_code, 200)
        self.assertEqual(self._detail()["loan_part"], 450.0)
        self.assertEqual(self._save(loan_account_id="boat").status_code, 200)
        d = self._detail()
        self.assertEqual((d["loan_account_id"], d["loan_part"]),
                         ("boat", None))
        self._save(loan_account_id="")

    def test_a_part_above_the_bill_refuses_the_save(self):
        r = self._save(loan_account_id="auto", loan_part=800, amount=777)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._detail()["amount"], 500)

    def test_the_picker_offers_the_prefill(self):
        auto = next(c for c in self._detail()["loans"] if c["id"] == "auto")
        self.assertEqual(auto["prefill"], 500.0)

    def test_a_refused_link_refuses_the_whole_save(self):
        r = self._save(loan_account_id="card", amount=777)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._detail()["amount"], 500)



class AMortgageBillInTheEditor(unittest.TestCase):
    """What the clients really send: the detail reply's suggestion is
    walked only once a save carries it as the part, a save of another
    field states nothing, and the server — not the suggestion — holds the
    part to the bill's amount."""
    RAW = AMortgageBillIsOfferedItsPartLessTheReportedEscrow.RAW

    @classmethod
    def setUpClass(cls):
        cls.client = _client()
        cls.client.post("/api/signup", data={
            "email": f"home-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        cls.pi = debt._up_to_cent(debt.amortized_payment(320_000.0, 5.5, 360))

    def setUp(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            for t in ("bills", "liabilities", "accounts"):
                conn.execute(f"DELETE FROM {t}")  # noqa: S608
            seed_accounts(conn)
            conn.execute("UPDATE accounts SET balance_current = 0 "
                         "WHERE id = 'card'")
            _loan(conn, "home", name="Example Home Loan", subtype="mortgage",
                  balance=286_000.0)
            conn.execute("INSERT INTO liabilities (account_id, raw) "
                         "VALUES ('home', %s)", (bills.jsonb(self.RAW),))
            write_config(conn, debt_plan={"method": "avalanche",
                                          "extra_monthly": 0, "debts": {}})
            add_bill(conn, "Example Home Loan", 2_650.0,
                     next_due=dt.date.today() + dt.timedelta(days=3))
        finally:
            conn.close()

    def _save(self, **body):
        return self.client.post("/api/bills/save", json={
            "payee": "Example Home Loan", "orig_payee": "Example Home Loan",
            "amount": 2_650, "cadence": "MONTHLY:1", **body})

    def _detail(self):
        return self.client.get("/api/bills/bill",
                               params={"payee": "Example Home Loan"}).json()

    def _home(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            r = debt.build(conn, dt.date.today())
        finally:
            conn.close()
        return r["plan"], next(d for d in r["debts"] if d["id"] == "home")

    def test_the_detail_offers_the_part_and_only_a_save_of_it_walks_it(self):
        home = next(c for c in self._detail()["loans"] if c["id"] == "home")
        offered = round(2_650.0 - (2_350.0 - self.pi), 2)
        self.assertEqual(home["prefill"], offered)
        before, _ = self._home()
        # the picker touched, the part box not: no part is sent
        self.assertEqual(self._save(loan_account_id="home").status_code, 200)
        # opening the bill again and saving another field
        self.assertEqual(self._save(amount=2_650).status_code, 200)
        self.assertIsNone(self._detail()["loan_part"])
        plan, d = self._home()
        self.assertEqual((d["payment_source"], plan), ("minimum", before))
        # the box saved with the suggestion: that is a statement
        self.assertEqual(self._save(loan_account_id="home",
                                    loan_part=offered).status_code, 200)
        _, d = self._home()
        self.assertEqual((d["payment"], d["payment_source"]),
                         (offered, "bills"))

    def test_the_server_holds_the_part_to_the_bill_not_the_suggestion(self):
        offered = next(c for c in self._detail()["loans"]
                       if c["id"] == "home")["prefill"]
        # the amount lowered below the suggestion in the same save
        r = self._save(amount=2_000, loan_account_id="home",
                       loan_part=offered)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self._detail()["amount"], 2_650)
        # saved, then the amount lowered alone: the walk takes the amount
        self.assertEqual(self._save(loan_account_id="home",
                                    loan_part=offered).status_code, 200)
        self.assertEqual(self._save(amount=2_000).status_code, 200)
        _, d = self._home()
        self.assertEqual((d["payment"], d["payment_source"]),
                         (2_000.0, "bills"))

if __name__ == "__main__":
    unittest.main()
