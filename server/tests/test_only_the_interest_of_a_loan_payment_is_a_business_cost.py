"""A business loan payment is a cost only in its interest
(specs/business-books.md, "A loan payment: only the interest is a cost").

The rest pays the debt down. Nothing the app is sent says how a payment
splits, so the owner enters the interest; until then the whole payment
counts and every figure that holds it says so. Counted whole in silence,
the profit and the tax estimate read too low; guessed, they would be wrong
on a filed return.

Figures and names are invented.
"""
import csv
import datetime as dt
import io
import os
import random
import sys
import types
import unittest
import uuid
import zipfile
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import books, entities, equity, selfemploy
from oikonome.sync import landers

from .util import (_admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts,
                   write_config)

YEAR = 2026
TODAY = dt.date(2026, 11, 15)
ONLY_INTEREST = ("Only the interest is deductible: enter each payment's "
                 "interest under Books.")


class _Biz(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"lp-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.eid = self._business("Quarry Road Joinery", "biz")

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _business(self, name, account, start="2025-01-01", **kw):
        eid = entities.create_entity(
            self.conn, name=name, structure="sole_prop",
            business_start_date=start, **kw)["id"]
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1',%s,'depository','checking',"
            "4000)", (account, name + " Checking"))
        entities.assign_account(self.conn, account, eid)
        return eid

    def _pay(self, tid, day=dt.date(YEAR, 3, 5), amount=1250.0, *,
             interest=None, account="biz", name="VAN LOAN PMT",
             primary="LOAN_PAYMENTS", line="Interest", bucket="operating",
             **kw):
        add_txn(self.conn, day, amount, name, account=account,
                primary=primary, txn_id=tid, **kw)
        if interest is not None:
            books.classify(self.conn, tid, bucket, sched_c_line=line,
                           interest_amount=interest)
        return tid

    def _income(self, amount=30000.0, day=dt.date(YEAR, 2, 1),
                account="biz"):
        add_txn(self.conn, day, -amount, "CLIENT PAYMENT", account=account,
                primary="INCOME", txn_id=f"inc-{account}-{day}")

    def _row(self, tid, year=YEAR):
        return next(t for t in books.entity_transactions(
            self.conn, self.eid, year) if t["id"] == tid)

    def _pnl(self, year=YEAR):
        return books.pnl(self.conn, self.eid, year)

    def _est(self, year=YEAR, today=TODAY, eid=None):
        return selfemploy.estimated_tax(self.conn, eid or self.eid, year,
                                        today=today)


class TheSixCases(_Biz):
    def test_entered_interest_is_the_only_cost(self):
        self._income()
        self._pay("p")
        profit, tax = self._pnl()["net_operating"], self._est()
        books.classify(self.conn, "p", "operating", sched_c_line="Interest",
                       interest_amount=210)
        p, est = self._pnl(), self._est()
        self.assertEqual(p["operating_expenses"], 210.0)
        self.assertEqual(p["operating_by_line"], {"Interest": 210.0})
        self.assertEqual(p["net_operating"], profit + 1040.0)
        self.assertEqual(est["net_profit"], tax["net_profit"] + 1040.0)
        self.assertGreater(est["total_estimated"], tax["total_estimated"])
        self.assertIsNone(p["principal_unknown"])
        self.assertIsNone(p["principal_note"])
        self.assertIsNone(est["principal_note"])
        row = self._row("p")
        self.assertEqual((row["cost_amount"], row["principal_amount"],
                          row["interest_amount"], row["ledger_line"]),
                         (210.0, 1040.0, 210.0, "Interest"))

    def test_a_payment_with_nothing_entered_counts_whole_and_says_so(self):
        self._income()
        self._pay("p", dt.date(YEAR, 11, 3))
        self._pay("q", dt.date(YEAR, 4, 3))
        p, est = self._pnl(), self._est()
        note = ("Includes $2,500.00 of loan payments, principal included. "
                + ONLY_INTEREST)
        self.assertEqual(p["operating_expenses"], 2500.0)
        self.assertEqual(p["principal_unknown"],
                         {"amount": 2500.0, "count": 2,
                          "capitalized_amount": 0.0,
                          "unmatched_returns": 0.0,
                          "unfiled_returns": 0.0})
        self.assertEqual((p["principal_note"], est["principal_note"]),
                         (note, note))
        self.assertEqual(est["principal_unknown"], p["principal_unknown"])
        month = books.period_profit(self.conn, self.eid, f"{YEAR}-11")
        self.assertEqual(month["principal_unknown"]["amount"], 1250.0)
        self.assertIn("$1,250.00", month["principal_note"])
        row = self._row("p")
        self.assertTrue(row["loan_payment"] and row["includes_principal"])
        self.assertIsNone(row["principal_amount"])
        self.assertEqual(row["ledger_line"],
                         books.UNLINED + " (includes principal)")

    def test_a_payment_that_was_all_principal_is_no_cost_and_no_flag(self):
        self._pay("p", interest=0)
        p = self._pnl()
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertEqual(p["operating_by_line"], {})
        self.assertIsNone(p["principal_note"])
        self.assertFalse(self._row("p")["includes_principal"])
        # and its return gives nothing back
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0)
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)
        self.assertEqual(str(self._row("back")["cost_amount"]), "0.0")

    def test_a_returned_payment_reverses_what_was_counted(self):
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0)
        self.assertEqual(self._row("back")["cost_amount"], -210.0)
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)
        self.assertEqual(self._pnl()["operating_by_line"], {})
        books.classify(self.conn, "p", "operating", interest_amount=None)
        self.assertEqual(self._row("back")["cost_amount"], -1250.0)
        p = self._pnl()
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertIsNone(p["principal_unknown"])

    def test_a_loan_paid_from_the_owners_card_is_contributed_whole(self):
        self._pay("p", account="card", interest=210)
        entities.assign_transaction(self.conn, "p", self.eid)
        cap = equity.capital_summary(self.conn, self.eid, today=TODAY)
        self.assertEqual(cap["paid_personally"], 1250.0)
        self.assertEqual(cap["contributions"], 1250.0)
        self.assertEqual(cap["net_income"], -210.0)
        self.assertEqual(cap["capital_balance"], 1040.0)

    def test_card_payments_transfers_and_loan_proceeds_are_as_before(self):
        self._pay("cc", detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        self._pay("out", primary="TRANSFER_OUT", name="TO SAVINGS")
        self._pay("in", amount=-9000.0, primary="LOAN_DISBURSEMENTS",
                  name="LENDER ADVANCE")
        self._pay("chair", amount=80.0, primary="GENERAL_MERCHANDISE",
                  name="CHAIR SHOP")
        p = self._pnl()
        self.assertEqual((p["revenue"], p["operating_expenses"]),
                         (0.0, 80.0))
        self.assertIsNone(p["principal_note"])
        got = {t["id"]: (t["role"], t["cost_amount"], t["loan_payment"])
               for t in books.entity_transactions(self.conn, self.eid)}
        self.assertEqual(got, {"cc": ("card_payment", None, False),
                               "out": ("owner_out", None, False),
                               "in": ("loan_in", None, False),
                               "chair": ("cost", 80.0, False)})


class WhatIsALoanPayment(_Biz):
    def _filed(self, override, source):
        """A payment the bank called a loan payment, filed elsewhere."""
        self._pay("p")
        self.conn.execute(
            "UPDATE transactions SET category_plaid = 'LOAN_PAYMENTS', "
            "category_override = %s, override_source = %s WHERE id = 'p'",
            (override, source))
        return self._row("p")

    def test_a_merchant_rule_leaves_the_banks_word_standing(self):
        for source in (None, "bill"):
            with self.subTest(source=source):
                row = self._filed("GENERAL_SERVICES", source)
                self.assertTrue(row["includes_principal"])

    def test_the_persons_own_category_on_the_row_wins(self):
        self.assertFalse(self._filed("GENERAL_SERVICES", "user")
                         ["loan_payment"])
        self.assertTrue(self._filed("LOAN_PAYMENTS", "user")["loan_payment"])

    def test_a_row_that_is_now_a_transfer_is_none(self):
        row = self._filed("TRANSFER_OUT", None)
        self.assertEqual((row["role"], row["loan_payment"]),
                         ("owner_out", False))

    def test_stated_interest_applies_whatever_the_category_becomes(self):
        self._filed("GENERAL_SERVICES", "user")
        books.classify(self.conn, "p", "operating", interest_amount=210)
        row = self._row("p")
        self.assertEqual((row["cost_amount"], row["loan_payment"]),
                         (210.0, True))

    def test_a_lease_the_bank_calls_a_loan_is_not_flagged(self):
        self._pay("p")
        books.classify(self.conn, "p", "operating",
                       sched_c_line="Rent or lease")
        self.assertFalse(self._row("p")["includes_principal"])
        self.assertIsNone(self._pnl()["principal_note"])
        # the Interest line without an amount still is
        books.classify(self.conn, "p", "operating", sched_c_line="Interest")
        self.assertTrue(self._row("p")["includes_principal"])
        self.assertEqual(self._row("p")["ledger_line"],
                         "Interest (includes principal)")

    def test_interest_over_a_payment_that_shrank_is_capped_at_it(self):
        self._pay("p", interest=210)
        self.conn.execute("UPDATE transactions SET amount = 90 "
                          "WHERE id = 'p'")
        self.assertEqual(self._row("p")["cost_amount"], 90.0)

    def test_vehicle_costs_take_the_interest_only(self):
        self._pay("p", interest=210, line="Car and truck expenses")
        self.assertEqual(self._pnl()["vehicle_expenses"], 210.0)


class WhatAReturnReverses(_Biz):
    def test_part_of_a_payment_back_reverses_that_part_of_the_interest(self):
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -500.0)
        self.assertEqual(self._row("back")["cost_amount"], -84.0)
        self.assertEqual(self._row("back")["principal_amount"], -416.0)

    def _returned(self, tid):
        """The payments a refund gives back, and the rest of it."""
        r = self._row(tid)
        return ([p["txn_id"] for p in r["returned_payments"] or ()],
                r["unmatched_return"])

    def test_more_back_than_was_paid_is_said(self):
        for tid, interest, counted in (("p", 210, 210.0),
                                       ("q", None, 1250.0)):
            with self.subTest(interest=interest):
                self._pay(tid, interest=interest, name=f"{tid} VAN LOAN")
                self._pay("back" + tid, dt.date(YEAR, 3, 9), -1450.0,
                          name=f"{tid} VAN LOAN")
                row = self._row("back" + tid)
                self.assertEqual(row["cost_amount"], -counted - 200.0)
                self.assertEqual(self._returned("back" + tid),
                                 ([tid], 200.0))
        self.assertEqual(self._pnl()["principal_note"],
                         "$400.00 of returned loan payments matched no "
                         "payment in the books. Costs are lower, and profit "
                         "higher, by that amount.")

    def test_one_return_of_several_payments_gives_back_each(self):
        for interest, cost in ((None, -1390.0), (130, -260.0)):
            with self.subTest(interest=interest):
                self.conn.execute("DELETE FROM business_txn_class")
                self.conn.execute("DELETE FROM transactions")
                self._pay("p", amount=760.0, interest=interest)
                self._pay("q", dt.date(YEAR, 4, 5), 630.0, interest=interest)
                self._pay("back", dt.date(YEAR, 4, 9), -1390.0)
                self.assertEqual(self._returned("back"), (["q", "p"], None))
                self.assertEqual(self._row("back")["cost_amount"], cost)
                self.assertEqual(self._pnl()["operating_expenses"], 0.0)
                self.assertIsNone(self._pnl()["principal_note"])

    def test_less_than_half_a_cent_back_is_nothing(self):
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -0.004)
        self._pay("tiny", dt.date(YEAR, 3, 7), 0.004)
        self.assertEqual(round(self._pnl()["operating_expenses"], 2), 210.0)

    def test_a_return_filed_as_something_else_is_asked_about(self):
        """Matching it by amount alone would be a guess on a tax figure;
        said nowhere, the profit reads too high by the principal."""
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0,
                  name="RETURNED ITEM CREDIT", primary="BANK_FEES")
        p = self._pnl()
        self.assertEqual(p["operating_expenses"], 210.0 - 1250.0)
        self.assertEqual(
            p["principal_note"],
            "$1,250.00 that came back equals a loan payment but is not filed "
            "as one, so costs are lower, and profit higher, by all of it. "
            "If it is that payment coming back, change its category to Loan Payments.")
        self._category("back", "LOAN_PAYMENTS")
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)
        self.assertIsNone(self._pnl()["principal_note"])
        # any other category the person picks is an answer too
        self._category("back", "GENERAL_SERVICES")
        self.assertIsNone(self._pnl()["principal_note"])

    def test_the_lenders_shorter_name_is_asked_about_too(self):
        self._pay("p", interest=210, name="CEDAR LENDING VAN 4471")
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0, name="CEDAR LENDING",
                  primary="GENERAL_SERVICES")
        self.assertTrue(self._row("back")["unfiled_return"])

    def _category(self, tid, cat):
        self.conn.execute(
            "UPDATE transactions SET category_override = %s, "
            "override_source = 'user' WHERE id = %s", (cat, tid))

    def test_a_fee_the_lender_gives_back_reverses_in_full(self):
        self._pay("p", interest=210)
        self._pay("fee", dt.date(YEAR, 3, 9), -27.0, primary="BANK_FEES")
        self.assertEqual(self._row("fee")["cost_amount"], -27.0)
        self.assertEqual(self._returned("fee"), ([], None))

    def test_the_full_payment_back_under_another_category_is_its_return(self):
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0, primary="BANK_FEES")
        self.assertEqual(self._row("back")["cost_amount"], -210.0)

    def test_a_return_the_bank_names_itself_finds_the_payment(self):
        self._pay("p", interest=210)
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0,
                  name="RETURNED ITEM CREDIT")
        self.assertEqual(self._row("back")["cost_amount"], -210.0)
        # it lands on the payment's line, not on one of its own
        self.assertEqual(self._pnl()["operating_by_line"], {})
        # another account's payment of the same amount is another loan's
        self.conn.execute("UPDATE transactions SET account_id = 'card', "
                          "entity_id = %s WHERE id = 'p'", (self.eid,))
        self.assertEqual(self._row("back")["cost_amount"], -1250.0)

    def test_a_return_with_a_bucket_of_its_own_still_finds_the_payment(self):
        # the payment in one year, its return in the next: a year and all
        # years must cost the return alike
        self._pay("p", dt.date(YEAR - 1, 12, 28), interest=210)
        self._pay("back", dt.date(YEAR, 1, 4), -1250.0)
        books.classify(self.conn, "back", "operating")
        self.assertEqual(self._row("back")["cost_amount"], -210.0)
        self.assertEqual(self._row("back", None)["cost_amount"], -210.0)
        self.assertEqual(self._pnl()["operating_expenses"], -210.0)
        self.assertEqual(self._pnl(None)["operating_expenses"], 0.0)

    def test_a_return_that_matches_nothing_reverses_in_full_and_says_so(self):
        self._pay("back", dt.date(YEAR, 3, 9), -700.0)
        p = self._pnl()
        self.assertEqual(p["operating_expenses"], -700.0)
        self.assertEqual(p["principal_unknown"]["unmatched_returns"], 700.0)
        self.assertEqual(
            p["principal_note"],
            "$700.00 of returned loan payments matched no payment in the "
            "books. Costs are lower, and profit higher, by that amount.")

    def test_a_returned_payment_leaves_the_count_and_the_sum(self):
        self._pay("p")
        self._pay("q", dt.date(YEAR, 4, 5))
        self._pay("back", dt.date(YEAR, 4, 9), -1250.0)
        got = self._pnl()["principal_unknown"]
        self.assertEqual((got["amount"], got["count"]), (1250.0, 1))

    def test_client_payments_of_the_same_amount_return_nothing(self):
        """A bank files many a client's payment under a spending category,
        so the books read it as a refund. Matched to a loan payment of its
        amount it would vanish from profit and take the note with it."""
        for m in range(1, 7):
            self._pay(f"l{m}", dt.date(YEAR, m, 5), 640.0)
            self._pay(f"c{m}", dt.date(YEAR, m, 20), -640.0,
                      name="HARBOR CAFE", primary="GENERAL_SERVICES")
        p = self._pnl()
        self.assertEqual(p["net_operating"], 0.0)
        self.assertEqual((p["principal_unknown"]["amount"],
                          p["principal_unknown"]["count"]), (3840.0, 6))
        for m in range(1, 7):
            books.classify(self.conn, f"l{m}", "operating",
                           sched_c_line="Interest", interest_amount=70)
        self.assertEqual(self._pnl()["net_operating"], 3840.0 - 420.0)
        self.assertEqual(self._returned("c1"), ([], None))
        self.assertFalse(self._row("c1")["unfiled_return"])

    def test_one_payment_comes_back_once(self):
        self._pay("p", interest=210)
        for i in range(3):
            self._pay(f"back{i}", dt.date(YEAR, 3, 9 + i), -1250.0,
                      name="RETURNED ITEM CREDIT")
        rows = [self._row(f"back{i}") for i in range(3)]
        self.assertEqual([r["cost_amount"] for r in rows],
                         [-210.0, -1250.0, -1250.0])
        self.assertEqual([self._returned(r["id"]) for r in rows],
                         [(["p"], None), ([], 1250.0), ([], 1250.0)])

    def test_parts_of_a_payment_never_reverse_more_than_it_counted(self):
        for tid, interest, counted in (("p", 210, 210.0),
                                       ("q", None, 1250.0)):
            with self.subTest(interest=interest):
                self._pay(tid, interest=interest, name=f"{tid} VAN LOAN")
                got = []
                for i, part in enumerate((417.0, 417.0, 416.0)):
                    self._pay(f"{tid}{i}", dt.date(YEAR, 3, 9 + i), -part,
                              name=f"{tid} VAN LOAN")
                    got.append(self._row(f"{tid}{i}")["cost_amount"])
                self.assertEqual(round(sum(got), 2), -counted)
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)
        self.assertIsNone(self._pnl()["principal_note"])

    def test_two_returns_take_two_payments(self):
        self._pay("p", interest=210)
        self._pay("q", dt.date(YEAR, 4, 5), interest=130)
        self._pay("one", dt.date(YEAR, 4, 9), -1250.0)
        self._pay("two", dt.date(YEAR, 4, 10), -1250.0)
        self.assertEqual([self._returned(t) for t in ("one", "two")],
                         [(["q"], None), (["p"], None)])
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)

    def test_a_fee_in_the_lenders_name_does_not_hide_the_payment(self):
        self._pay("p", interest=210, name="CEDAR LENDING VAN 4471")
        self._pay("fee", dt.date(YEAR, 3, 7), 27.0, name="CEDAR LENDING",
                  primary="BANK_FEES")
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0, name="CEDAR LENDING")
        self.assertNotEqual(self._row("p")["payee"], self._row("fee")["payee"])
        self.assertEqual(self._returned("back"), (["p"], None))
        p = self._pnl()
        self.assertEqual(p["operating_expenses"], 27.0)
        self.assertEqual(p["operating_by_line"].get("Interest", 0.0), 0.0)
        self.assertIsNone(p["principal_note"])

    def test_a_fee_given_back_under_the_loans_category_is_the_fee(self):
        self._pay("p", interest=210)
        self._pay("fee", dt.date(YEAR, 3, 7), 27.0, primary="BANK_FEES")
        self._pay("back", dt.date(YEAR, 3, 9), -27.0)
        self.assertEqual(self._row("back")["cost_amount"], -27.0)
        self.assertEqual(self._returned("back"), ([], None))
        self.assertEqual(self._pnl()["operating_expenses"], 210.0)

    def test_a_return_of_another_periods_payment_hides_no_principal(self):
        self._pay("oct", dt.date(YEAR, 10, 28))
        self._pay("back", dt.date(YEAR, 11, 2), -1250.0)
        self._pay("nov", dt.date(YEAR, 11, 4))

        def month(m):
            got = books.period_profit(self.conn, self.eid, f"{YEAR}-{m}")[
                "principal_unknown"]
            return got and (got["amount"], got["count"])
        self.assertEqual(month(10), (1250.0, 1))
        self.assertEqual(month(11), (1250.0, 1))
        whole = self._pnl()["principal_unknown"]
        self.assertEqual((whole["amount"], whole["count"]), (1250.0, 1))

    def test_a_category_the_person_chose_holds_through_the_totals(self):
        """The totals re-read rows that no longer say who chose the
        category, and must not decide again what is a loan payment."""
        self._pay("p", interest=None, line=None)
        self.conn.execute(
            "UPDATE transactions SET category_override = 'GENERAL_SERVICES', "
            "override_source = 'user' WHERE id = 'p'")
        self._pay("back", dt.date(YEAR, 3, 9), -1250.0,
                  name="RETURNED ITEM CREDIT")
        self.assertEqual(self._returned("back"), ([], 1250.0))
        self.assertEqual(self._pnl()["operating_expenses"], 0.0)


class AnyMixOfMoneyAddsUp(_Biz):
    """Profit is income, less ordinary costs, plus refunds, less each loan
    payment's interest (all of it while not said), where a return gives
    back only what its payment counted. The expected figures are added up
    as the rows are made, never read from the books."""

    def _add(self, day, amount, name, primary):
        tid = f"r{self.n}"
        self.n += 1
        self._pay(tid, day, amount, name=name, primary=primary)
        return tid

    def _mix(self, rng):
        want = {YEAR - 1: 0.0, YEAR: 0.0}       # profit by year
        unknown = {YEAR - 1: 0.0, YEAR: 0.0}    # principal still in it
        used = set()

        def fresh(lo, hi):
            while True:
                v = round(rng.uniform(lo, hi), 2)
                if v not in used:
                    used.add(v)
                    return v
        for i in range(24):
            day = dt.date(YEAR - 1, 1, 10) + dt.timedelta(days=29 * i)
            later = day + dt.timedelta(days=rng.randint(1, 12))
            loan = fresh(300, 2000)
            lender = rng.choice(("ALDER LENDING", "BIRCH FINANCE"))
            pid = self._add(day, loan, lender, "LOAN_PAYMENTS")
            said = rng.random() < 0.6
            counted = loan
            if said:
                counted = round(loan * rng.choice((0, 0.07, 0.31, 1)), 2)
                books.classify(self.conn, pid, "operating",
                               sched_c_line="Interest",
                               interest_amount=counted)
            want[day.year] -= counted
            if not said:
                unknown[day.year] += loan
            if rng.random() < 0.4:              # a late fee, maybe credited
                fee = fresh(20, 60)
                self._add(day, fee, lender, "BANK_FEES")
                want[day.year] -= fee
                if rng.random() < 0.5:
                    self._add(later, -fee, lender, "BANK_FEES")
                    want[later.year] += fee
            kind = rng.choice(("none", "whole", "bank", "parts"))
            if kind in ("whole", "bank"):
                self._add(later, -loan, lender if kind == "whole"
                          else f"RETURNED ITEM {i}", "LOAN_PAYMENTS")
            elif kind == "parts":
                part = fresh(100, loan - 100)
                for v in (part, round(loan - part, 2)):
                    self._add(later, -v, lender, "LOAN_PAYMENTS")
            if kind != "none":
                want[later.year] += counted
                if not said and later.year == day.year:
                    unknown[day.year] -= loan
            # a client pays, sometimes exactly what the loan took, and the
            # bank files it as income or as some spending category
            paid = loan if rng.random() < 0.5 else fresh(200, 3000)
            self._add(later, -paid, f"CLIENT {rng.randint(1, 400)}",
                      rng.choice(("INCOME", "GENERAL_SERVICES",
                                  "GENERAL_MERCHANDISE")))
            want[later.year] += paid
            cost = fresh(30, 900)               # an ordinary purchase
            shop = f"SUPPLY HOUSE {i}"
            self._add(day, cost, shop, "GENERAL_MERCHANDISE")
            want[day.year] -= cost
            if rng.random() < 0.4:
                back = cost if rng.random() < 0.5 else fresh(1, cost)
                self._add(later, -back, shop, "GENERAL_MERCHANDISE")
                want[later.year] += back
        return want, unknown

    def test_profit_and_the_principal_in_it(self):
        self.n = 0
        for seed in range(12):
            with self.subTest(seed=seed):
                self.conn.execute("DELETE FROM business_txn_class")
                self.conn.execute("DELETE FROM transactions")
                want, unknown = self._mix(random.Random(seed))
                for y in want:
                    p = self._pnl(y)
                    self.assertAlmostEqual(p["net_operating"], want[y], 2)
                    self.assertAlmostEqual(
                        (p["principal_unknown"] or {"amount": 0})["amount"],
                        unknown[y], 2)
                self.assertAlmostEqual(self._pnl(None)["net_operating"],
                                       sum(want.values()), 2)

    def test_every_dollar_back_is_reversed_or_reported(self):
        """For each payee: what its returns reverse = min(returned,
        counted), and returned = reversed + what is said to match nothing.
        Where the interest is stated, a dollar of the payment stands for
        its share of that interest."""
        self.n = 0
        for seed in range(20):
            rng = random.Random(seed)
            with self.subTest(seed=seed):
                self.conn.execute("DELETE FROM business_txn_class")
                self.conn.execute("DELETE FROM transactions")
                want = []
                for payee, stated in (("ALDER LENDING", False),
                                      ("BIRCH FINANCE", True)):
                    paid = counted = returned = 0.0
                    for m in range(1, rng.randint(2, 7)):
                        v = round(rng.uniform(100, 900), 2)
                        tid = self._add(dt.date(YEAR, m, 3), v, payee,
                                        "LOAN_PAYMENTS")
                        i = round(v * rng.random(), 2) if stated else v
                        if stated:
                            books.classify(self.conn, tid, "operating",
                                           interest_amount=i)
                        paid, counted = paid + v, counted + i
                    back = set()
                    for d in range(rng.randint(1, 6)):
                        v = round(rng.uniform(1, 1200), 2)
                        back.add(self._add(dt.date(YEAR, 7, 1 + d), -v,
                                           payee, "LOAN_PAYMENTS"))
                        returned += v
                    want.append((stated, paid, counted, returned, back))
                rows = books.entity_transactions(self.conn, self.eid, YEAR)
                for stated, paid, counted, returned, back in want:
                    mine = [r for r in rows if r["id"] in back]
                    parts = [p for r in mine
                             for p in r["returned_payments"] or ()]
                    given = sum(p["amount"] for p in parts)
                    cost = -sum(p["cost_amount"] for p in parts)
                    unmatched = sum(r["unmatched_return"] or 0 for r in mine)
                    self.assertAlmostEqual(given, min(returned, paid), 2)
                    self.assertAlmostEqual(given + unmatched, returned, 2)
                    self.assertAlmostEqual(
                        -sum(r["cost_amount"] for r in mine),
                        cost + unmatched, 2)
                    if not stated or returned >= paid:
                        self.assertAlmostEqual(cost, min(returned, counted),
                                               2)
                    self.assertLessEqual(round(cost, 2), round(counted, 2))


class MatchingStaysCheap(unittest.TestCase):
    """The P&L matches every refund of the business's whole history on each
    read, so the work must grow with the rows, not with rows x refunds.
    Counted in bytecode steps, which no busy machine changes."""

    def _steps(self, n, amount, payee, category):
        rows = []
        for i in range(n):
            back = i % 10 == 9
            v = amount(i, back)
            rows.append({
                "id": f"t{i}", "payee": payee(i, back),
                "date": (dt.date(YEAR, 1, 1)
                         + dt.timedelta(days=i * 300 // n)).isoformat(),
                "amount": -v if back else v, "net_amount": -v if back else v,
                "category": category(i, back), "bucket": "operating",
                "account_id": "biz", "sched_c_line": None,
                "interest_amount": None})
        steps = 0

        def trace(frame, event, arg):
            nonlocal steps
            if frame.f_code.co_filename != books.__file__:
                return None
            frame.f_trace_opcodes = True
            steps += event == "opcode"
            return trace
        before = sys.gettrace()
        sys.settrace(trace)
        try:
            books._count_costs(rows)
            index = books._cost_index(rows, None)
            returns = books._match_returns(rows, index)
            for t in rows:
                if t["amount"] < 0:
                    books._count_refund(t, returns)
                    books._reversed_cost(t, index)
        finally:
            sys.settrace(before)
        return steps

    def test_work_grows_with_the_rows(self):
        def lender(i, back):
            return "ALDER LENDING"

        def bank_named(i, back):
            return f"ITEM {i}" if back else "ALDER LENDING"

        def loan(i, back):
            return "LOAN_PAYMENTS"
        shapes = {
            "parts of payments back": (
                lambda i, back: 31.0 if back else 500.0 + i / 100,
                lender, loan),
            "more back than was paid": (
                lambda i, back: 90000.0 if back else 40.0, lender, loan),
            "every row one amount, named by the bank": (
                lambda i, back: 75.0, bank_named, loan),
            "fees the size of a payment": (
                lambda i, back: 75.0, bank_named,
                lambda i, back: "BANK_FEES" if back else "LOAN_PAYMENTS"),
            "one shop, no two amounts alike": (
                lambda i, back: 20.0 + i / 100, lambda i, back: "TOOL BARN",
                lambda i, back: "GENERAL_MERCHANDISE"),
        }
        for name, shape in shapes.items():
            with self.subTest(name):
                few, many = (self._steps(n, *shape) for n in (300, 2400))
                self.assertLess(many / few, 10, (few, many))


class StartUpCosts(_Biz):
    def setUp(self):
        super().setUp()
        self.new = self._business("Quarry Road Tiling", "new", "2026-06-01")
        self._income(account="new", day=dt.date(YEAR, 7, 1))

    def test_a_pre_opening_payment_is_capitalized_at_its_interest(self):
        self._pay("p", account="new")
        p = books.pnl(self.conn, self.new, YEAR)
        self.assertEqual(p["startup_195"], 1250.0)
        self.assertEqual(p["principal_unknown"]["capitalized_amount"], 1250.0)
        self.assertEqual(p["principal_unknown"]["amount"], 0.0)
        self.assertTrue(p["principal_note"].startswith(
            "Organizational and start-up costs include $1,250.00"))
        est = self._est(eid=self.new)
        self.assertEqual(est["principal_unknown"]["capitalized_amount"],
                         1250.0)
        # this month's operating profit holds none of it
        self.assertIsNone(books.period_profit(
            self.conn, self.new, f"{YEAR}-03")["principal_note"])
        books.classify(self.conn, "p", "startup_195", interest_amount=210)
        p = books.pnl(self.conn, self.new, YEAR)
        self.assertEqual(p["startup_deduction"]["total"], 210.0)
        self.assertIsNone(p["principal_note"])

    def test_the_estimate_flags_them_only_while_they_are_deducted(self):
        self._pay("p", dt.date(YEAR - 1, 12, 1), account="new")
        # capitalized last year, deducted from the year it opened
        self.assertIsNone(self._est(YEAR - 1, eid=self.new)["principal_note"])
        self.assertIsNotNone(self._est(eid=self.new)["principal_note"])

    def test_a_payment_that_was_all_principal_never_dates_the_opening(self):
        rows = [dict(amount=a, date=d, category="LOAN_PAYMENTS",
                     bucket="startup_195", sched_c_line=None, payee="x",
                     net_amount=a, interest_amount=i)
                for a, d, i in ((400.0, "2026-02-01", 40.0),
                                (400.0, "2026-05-01", 0.0))]
        self.assertEqual(books._last_capitalized(rows, None),
                         dt.date(2026, 2, 1))
        # an ordinary cost that nets to nothing dates it as it always did
        rows[1].update(category="GENERAL_SERVICES", interest_amount=None,
                       net_amount=0.0)
        self.assertEqual(books._last_capitalized(rows, None),
                         dt.date(2026, 5, 1))


class TheEstimateSaysWhosePayments(_Biz):
    def test_last_years_payments_while_the_estimate_stands_on_them(self):
        self._income(day=dt.date(YEAR - 1, 2, 1))
        self._pay("p", dt.date(YEAR - 1, 5, 5), 1200.0)
        est = self._est(today=dt.date(YEAR, 1, 10))
        self.assertEqual(est["basis"], "prior_year")
        self.assertEqual(est["principal_unknown"]["amount"], 1200.0)
        self.assertEqual(
            est["principal_note"],
            "Includes $1,200.00 of loan payments, principal included. Of "
            f"that, $1,200.00 was paid in {YEAR - 1}. " + ONLY_INTEREST)
        self.assertNotIn("_principal", est)
        # by summer it stands on its own year
        self.assertIsNone(self._est(today=dt.date(YEAR, 7, 1))
                          ["principal_note"])

    def test_another_business_that_shares_the_wage_base(self):
        other = self._business("Quarry Road Rentals", "biz2",
                               owner="primary")
        entities.update_entity(self.conn, self.eid, owner="primary")
        self._income()
        self._income(account="biz2")
        self._pay("p", account="biz2", amount=800.0)
        est = self._est()
        self.assertEqual(est["principal_unknown"]["amount"], 800.0)
        self.assertIn("Of that, $800.00 was paid by your other businesses.",
                      est["principal_note"])
        # its own page names no other business
        self.assertNotIn("Of that", self._est(eid=other)["principal_note"])
        # a business that is somebody else's is not in this estimate
        entities.update_entity(self.conn, other, owner="spouse")
        self.assertIsNone(self._est()["principal_note"])


class CapitalAndCash(_Biz):
    def _sheet(self):
        return selfemploy.balance_sheet(self.conn, self.eid)

    def test_known_principal_is_named_when_no_loan_is_linked(self):
        self._pay("p", interest=210)
        self._pay("q", dt.date(YEAR, 4, 5), interest=130)
        self._pay("back", dt.date(YEAR, 4, 9), -1250.0)
        line = ("$1,040.00 is loan principal paid: it is not a cost, and no "
                "loan account is linked to this business to show the debt "
                "going down.")
        # cash 4,000 against capital −210: 4,210, of which the principal
        # explains −1,040 and the rest is what was there before
        got = self._sheet()["reconcile"]
        self.assertIn(line, got)
        self.assertTrue(any(s.startswith("$5,250.00 the books cannot see")
                            for s in got), got)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('van','it1','Van Loan','loan','auto',"
            "18000)")
        entities.assign_account(self.conn, "van", self.eid)
        self.assertNotIn("loan principal", " ".join(
            self._sheet()["reconcile"]))

    def test_the_note_is_printed_beside_capital(self):
        self._pay("p", dt.date(YEAR - 1, 3, 5))
        want = ("Net income counts $1,250.00 of loan payments as costs, "
                "principal included. " + ONLY_INTEREST)
        self.assertEqual(self._sheet()["principal_note"], want)
        self.assertEqual(equity.capital_summary(
            self.conn, self.eid)["principal_note"], want)
        books.classify(self.conn, "p", "operating", interest_amount=0)
        self.assertIsNone(self._sheet()["principal_note"])


class TheRestoreLandsWhatThePageWouldTake(unittest.TestCase):
    def test_an_interest_no_page_would_take_lands_as_not_said(self):
        out = mock.Mock()
        ctx = types.SimpleNamespace()
        row = {"txn_id": "t", "bucket": "operating"}
        for cell, want in (("210.00", 210.0), ("0", 0.0), ("", None),
                           (None, None), ("-1", None), ("nan", None),
                           ("inf", None), ("1e999", None), ("1e13", None),
                           ("words", None)):
            with self.subTest(cell=cell):
                got = landers._business_txn_class(
                    {**row, "interest_amount": cell}, ctx, out)
                self.assertEqual(got["interest_amount"], want)
                self.assertEqual(got["bucket"], "operating")
        self.assertEqual(out.emptied.call_count, 6)
        # an archive from before the column
        self.assertIsNone(landers._business_txn_class(row, ctx, out)
                          ["interest_amount"])


class TheDoorAndTheDownloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web import security
        security._limiter._hits.clear()
        cls.client = TestClient(appmod.app)
        r = cls.client.post("/api/signup", data={
            "email": f"loan-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(self.conn.close)
        self.acct = f"b{uuid.uuid4().hex[:8]}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Shop Checking','depository',"
            "'checking',4000)", (self.acct,))
        self.eid = entities.create_entity(
            self.conn, name="Quarry Road Joinery", structure="sole_prop",
            business_start_date="2025-01-01")["id"]
        entities.assign_account(self.conn, self.acct, self.eid)
        self.base = f"/api/business/entities/{self.eid}"
        self.year = dt.date.today().year
        self.tx = add_txn(self.conn, dt.date(self.year, 1, 1), 1250.0,
                          "VAN LOAN PMT", account=self.acct,
                          primary="LOAN_PAYMENTS",
                          txn_id=f"p{uuid.uuid4().hex[:8]}")

    def _post(self, body, tx=None):
        return self.client.post(
            f"{self.base}/transactions/{tx or self.tx}/class",
            json={"bucket": "operating", **body})

    def _class(self, tx=None):
        r = self.conn.execute(
            "SELECT bucket, sched_c_line, interest_amount FROM "
            "business_txn_class WHERE txn_id = %s", (tx or self.tx,)
        ).fetchone()
        return r and (r["bucket"], r["sched_c_line"],
                      None if r["interest_amount"] is None
                      else float(r["interest_amount"]))

    def test_saving_interest_files_the_row_on_the_interest_line(self):
        r = self._post({"interest_amount": "210.00"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._class(), ("operating", "Interest", 210.0))

    def test_a_stored_bucket_and_line_stay(self):
        books.classify(self.conn, self.tx, "startup_195",
                       sched_c_line="Car and truck expenses")
        self.assertEqual(self._post({"interest_amount": 210}).status_code,
                         200)
        self.assertEqual(self._class(), ("startup_195",
                                         "Car and truck expenses", 210.0))

    def test_a_body_without_the_field_keeps_it_and_null_forgets_it(self):
        self._post({"interest_amount": 210})
        self._post({"bucket": "organizational"})
        self._post({"sched_c_line": "Office expense"})
        self.assertEqual(self._class(),
                         ("organizational", "Office expense", 210.0))
        for blank in (None, ""):
            self._post({"interest_amount": 210})
            self.assertEqual(self._post({"interest_amount": blank})
                             .status_code, 200)
            self.assertEqual(self._class(),
                             ("organizational", "Office expense", None))

    def test_forgetting_what_was_never_said_classifies_nothing(self):
        self.assertEqual(self._post({"interest_amount": None}).status_code,
                         200)
        self.assertIsNone(self._class())

    def test_amounts_no_payment_can_hold_are_refused(self):
        for bad in (-1, 1250.01, "words", "nan", True):
            with self.subTest(bad=bad):
                r = self._post({"interest_amount": bad})
                self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("between $0 and the payment's $1,250.00",
                      self._post({"interest_amount": 1450}).text)
        self.assertIsNone(self._class())

    def test_only_a_loan_payment_takes_interest_but_any_row_forgets_it(self):
        tx = add_txn(self.conn, dt.date(self.year, 1, 1), 60.0, "CHAIR SHOP",
                     account=self.acct, txn_id=f"c{uuid.uuid4().hex[:8]}")
        r = self._post({"interest_amount": 5}, tx)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Only a loan payment", r.text)
        # a stated payment that has since become a transfer
        self._post({"interest_amount": 210})
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'TRANSFER_OUT' WHERE id = %s", (self.tx,))
        self.assertEqual(self._post({"interest_amount": 9}).status_code, 400)
        self.assertEqual(self._post({"interest_amount": None}).status_code,
                         200)
        self.assertIsNone(self._class()[2])

    def test_every_reply_carries_the_servers_sentence(self):
        def notes():
            get = lambda p: self.client.get(self.base + p).json()
            pnl = get(f"/pnl?year={self.year}")
            return {"pnl": pnl["principal_note"],
                    "capital in the pnl": pnl["capital"]["principal_note"],
                    "estimate": get("/estimated-tax")["principal_note"],
                    "sheet": get("/balance-sheet")["principal_note"],
                    "equity": get("/equity")["capital"]["principal_note"],
                    "entity": get("")["capital"]["principal_note"]}
        for where, note in notes().items():
            self.assertIn("$1,250.00 of loan payments", note or "", where)
        self._post({"interest_amount": 210})
        self.assertEqual(set(notes().values()), {None})

    def test_filing_the_return_as_the_note_asks_settles_it(self):
        self._post({"interest_amount": 210})
        back = add_txn(self.conn, dt.date(self.year, 1, 2), -1250.0,
                       "RETURNED ITEM CREDIT", account=self.acct,
                       primary="BANK_FEES", txn_id=f"b{uuid.uuid4().hex[:8]}")

        def pnl():
            return self.client.get(f"{self.base}/pnl?year={self.year}").json()
        self.assertIn("change its category to Loan Payments",
                      pnl()["principal_note"])
        flow = self.client.get("/api/categories").json()["plaid_flow"]
        self.assertIn("LOAN_PAYMENTS", flow)
        self.assertEqual(self.client.post(
            f"/api/transactions/{back}/category",
            json={"category": "LOAN_PAYMENTS"}).status_code, 200)
        self.assertIsNone(pnl()["principal_note"])
        self.assertEqual(pnl()["operating_expenses"], 0.0)

    def test_a_row_says_nothing_internal(self):
        row = self.client.get(self.base + "/transactions").json()[
            "transactions"][0]
        self.assertNotIn("override_source", row)
        self.assertTrue(row["includes_principal"])

    def _files(self):
        q = f"?year={self.year}"
        z = zipfile.ZipFile(io.BytesIO(
            self.client.get(f"{self.base}/package.zip{q}").content))
        files = {n: z.read(n).decode() for n in z.namelist()}
        files["pnl.csv"] = self.client.get(f"{self.base}/pnl.csv{q}").text
        return files

    def _ledger(self, text):
        rows = list(csv.reader(io.StringIO(text)))
        head = next(i for i, r in enumerate(rows) if r and r[0] == "Date")
        return rows[head], rows[head + 1:]

    def test_the_downloads_gain_a_last_column_that_adds_up(self):
        add_txn(self.conn, dt.date(self.year, 1, 1), -70.0, "CLIENT",
                account=self.acct, primary="INCOME",
                txn_id=f"i{uuid.uuid4().hex[:8]}")
        self._post({"interest_amount": 210})
        files = self._files()
        for name in ("ledger.csv", "pnl.csv"):
            with self.subTest(name=name):
                head, rows = self._ledger(files[name])
                self.assertEqual(head, ["Date", "Payee", "Amount",
                                        "Net amount", "Bucket",
                                        "Schedule C line", "Category",
                                        "Counted as cost"])
                by = {r[1]: r for r in rows}
                self.assertEqual(by["VAN LOAN PMT"][2:],
                                 ["1250.00", "1250.00", "operating",
                                  "Interest", "LOAN_PAYMENTS", "210.00"])
                self.assertEqual(by["CLIENT"][-1], "")
        self.assertIn("Counted as cost", files["README.txt"])
        self.assertNotIn("principal included", "".join(files.values()))

    def test_the_downloads_say_when_principal_is_in_them(self):
        files = self._files()
        for name in ("README.txt", "profit-and-loss.csv", "pnl.csv",
                     "balance-sheet.csv"):
            self.assertIn("principal included",
                          " ".join(files[name].split()), name)
        self.assertIn("(includes principal)", files["ledger.csv"])


if __name__ == "__main__":
    unittest.main()
