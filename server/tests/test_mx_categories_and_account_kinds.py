"""An MX feed's category names and account types are read in the ledger's
own words: a transfer or card payment is not spending, groceries reach the
food bucket, and money owed on a credit line is never cash."""

import datetime as dt
import unittest

import httpx

from oikonome.db import crypto
from oikonome.engine import (books, budget, entities, forecast, reporting,
                             retirement)
from oikonome.sync import mx

from .util import make_db, write_config

DAY = dt.date(2026, 7, 10)


def _txn(guid, amount, kind, top, category, *, account="ACT-1",
         description=None, status="POSTED"):
    return {"guid": guid, "account_guid": account, "amount": amount,
            "type": kind, "transacted_at": f"{DAY.isoformat()}T12:00:00Z",
            "description": description or guid, "status": status,
            "top_level_category": top, "category": category}


def _transport(accounts, txns):
    pages = {"pagination": {"total_pages": 1}}
    bodies = {
        "/users": {"user": {"guid": "USR-1"}},
        "/users/USR-1/members": {"members": [
            {"guid": "MBR-1", "name": "Sample Credit Union"}], **pages},
        "/users/USR-1/accounts": {"accounts": [
            {"member_guid": "MBR-1", "currency_code": "USD", **a}
            for a in accounts], **pages},
        "/users/USR-1/transactions": {"transactions": txns, **pages},
    }

    def handler(request):
        body = bodies.get(request.url.path)
        return httpx.Response(200 if body else 404, json=body or {})
    return httpx.MockTransport(handler)


CHECKING = {"guid": "ACT-1", "name": "Checking", "type": "CHECKING",
            "balance": 5000.0}


class _Case(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        # only the feed's own accounts, so every figure below is theirs
        self.conn.execute("DELETE FROM accounts")
        write_config(self.conn)
        cfg = budget.load_config(self.conn)
        cfg.update(mx_client_id="cid", mx_env="sandbox",
                   mx_api_key=crypto.encrypt(self.conn, "key"))
        budget.save_config(self.conn, cfg)

    def sync(self, accounts=(CHECKING,), txns=()):
        return mx.sync(self.conn, transport=_transport(accounts, list(txns)))

    def row(self, guid):
        r = self.conn.execute(
            "SELECT category_primary AS p, category_detailed AS d,"
            " category_source AS s FROM transactions WHERE id = %s",
            (f"mx:{guid}",)).fetchone()
        return r["p"], r["d"], r["s"]


class CategoryTests(_Case):
    def test_transfers_and_card_payments_are_not_spending(self):
        self.sync(txns=[
            _txn("pay", 4000.0, "CREDIT", "Income", "Paycheck"),
            _txn("food", 100.0, "DEBIT", "Food & Dining", "Groceries"),
            _txn("save", 500.0, "DEBIT", "Transfer", "Transfer"),
            _txn("back", 300.0, "CREDIT", "Transfer", "Transfer"),
            _txn("card", 850.0, "DEBIT", "Transfer", "Credit Card Payment"),
        ])
        self.assertEqual(self.row("save")[0], "TRANSFER_OUT")
        self.assertEqual(self.row("back")[0], "TRANSFER_IN")
        self.assertEqual(self.row("card")[:2], (
            "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"))
        self.assertEqual(self.row("pay")[0], "INCOME")
        st = budget.month_status(self.conn, dt.date(2026, 7, 15),
                                 historical=True)
        self.assertEqual(st["buckets"]["food"]["actual"], 100)
        self.assertEqual(st["buckets"]["other"]["actual"], 0)

    def test_a_mortgage_payment_filed_under_transfer_stays_spending(self):
        self.sync(txns=[_txn("home", 1500.0, "DEBIT", "Transfer",
                             "Mortgage Payment")])
        self.assertEqual(self.row("home")[:2], (
            "LOAN_PAYMENTS", "LOAN_PAYMENTS_MORTGAGE_PAYMENT"))

    def test_a_row_sent_again_under_another_category_drops_the_detail(self):
        for was in ("Credit Card Payment", "Mortgage Payment"):
            with self.subTest(was=was):
                self.sync(txns=[_txn("moved", 850.0, "DEBIT", "Transfer",
                                     was)])
                self.assertEqual(self.row("moved")[0], "LOAN_PAYMENTS")
                self.sync(txns=[_txn("moved", 850.0, "DEBIT",
                                     "Food & Dining", "Groceries")])
                self.assertEqual(self.row("moved")[:2],
                                 ("FOOD_AND_DRINK", None))
        st = budget.month_status(self.conn, dt.date(2026, 7, 15),
                                 historical=True)
        self.assertEqual(st["buckets"]["food"]["actual"], 850)

    def test_a_row_sent_again_the_same_keeps_its_detail(self):
        card = _txn("card", 850.0, "DEBIT", "Transfer", "Credit Card Payment")
        self.sync(txns=[card])
        self.sync(txns=[card])
        # or under no category at all
        self.sync(txns=[{**card, "top_level_category": None,
                         "category": None}])
        self.assertEqual(self.row("card")[:2], (
            "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"))

    def test_every_mapped_name_is_a_category_the_ledger_knows(self):
        from oikonome.engine.categories import PLAID_PRIMARIES
        for top, primary in mx._TOP_LEVEL.items():
            self.assertIn(primary, PLAID_PRIMARIES, top)
        for name, primary in mx._CATEGORY.items():
            self.assertIn(primary, PLAID_PRIMARIES, name)

    def test_an_unplaced_or_unknown_name_is_left_to_the_categorizer(self):
        self.sync(txns=[
            _txn("a", 20.0, "DEBIT", "Uncategorized", "Uncategorized"),
            _txn("b", 20.0, "DEBIT", "Something New", "Something New"),
            # money out filed under Income, and money given back, are not pay
            _txn("c", 20.0, "DEBIT", "Income", "Paycheck"),
            _txn("d", 20.0, "CREDIT", "Income", "Reimbursement")])
        for g in "abcd":
            self.assertEqual(self.row(g), (None, None, None))

    def _store_as_before(self, guid, primary, source="import"):
        self.conn.execute(
            "UPDATE transactions SET category_primary = %s,"
            " category_detailed = NULL, category_source = %s WHERE id = %s",
            (primary, source, f"mx:{guid}"))

    def test_rows_stored_under_the_feeds_own_names_are_corrected(self):
        old = [
            _txn("food", 100.0, "DEBIT", "Food & Dining", "Groceries"),
            _txn("save", 500.0, "DEBIT", "Transfer", "Transfer"),
            _txn("card", 850.0, "DEBIT", "Transfer", "Credit Card Payment"),
            _txn("none", 9.0, "DEBIT", "Uncategorized", "Uncategorized"),
            _txn("rule", 30.0, "DEBIT", "Shopping", "Books")]
        self.sync(txns=old)
        self._store_as_before("food", "FOOD_&_DINING")
        self._store_as_before("save", "TRANSFER")
        self._store_as_before("card", "TRANSFER", None)
        self._store_as_before("none", "UNCATEGORIZED")
        self._store_as_before("rule", "ENTERTAINMENT", "rule_user")
        self.conn.execute("UPDATE transactions SET category_override = 'TRAVEL'"
                          " WHERE id = 'mx:food'")
        # the next pull's window no longer reaches them
        self.sync(txns=[])
        self.assertEqual(self.row("food")[0], "FOOD_AND_DRINK")
        self.assertEqual(self.row("save")[0], "TRANSFER_OUT")
        self.assertEqual(self.row("card")[1],
                         "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        self.assertEqual(self.row("none"), (None, None, None))
        self.assertEqual(self.row("rule"),
                         ("ENTERTAINMENT", None, "rule_user"))
        self.assertEqual(self.conn.execute(
            "SELECT category_override AS o FROM transactions"
            " WHERE id = 'mx:food'").fetchone()["o"], "TRAVEL")
        self.assertEqual(mx.repair_stored_categories(self.conn), 0)

    def test_stored_rows_are_corrected_after_the_keys_are_gone(self):
        from oikonome.jobs import worker
        self.sync(txns=[_txn("save", 500.0, "DEBIT", "Transfer", "Transfer")])
        self._store_as_before("save", "TRANSFER")
        cfg = budget.load_config(self.conn)
        cfg.pop("mx_client_id")
        budget.save_config(self.conn, cfg)
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        worker._sync_pass(self.conn, tid, 30, None, {})
        self.assertEqual(self.row("save")[0], "TRANSFER_OUT")


    TAX = ("GOVERNMENT_AND_NON_PROFIT",
           "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT")
    REFUND = ("INCOME", "INCOME_TAX_REFUND")

    def test_an_income_tax_payment_and_its_refund_are_named(self):
        for cat in ("Federal Tax", "State Tax", "Local Tax", "Taxes", None):
            self.assertEqual(mx._category(cat, "Taxes", 700.0), self.TAX, cat)
            self.assertEqual(mx._category(cat, "Taxes", -700.0), self.REFUND,
                             cat)
        # a tax on property or on a purchase is a cost, not the owner's
        for cat in ("Property Tax", "Sales Tax"):
            self.assertEqual(mx._category(cat, "Taxes", 700.0),
                             ("GOVERNMENT_AND_NON_PROFIT", None), cat)

    def test_the_owners_tax_from_the_business_account_is_no_cost(self):
        rows = [
            _txn("client", 30000.0, "CREDIT", "Income", "Income"),
            _txn("paper", 200.0, "DEBIT", "Shopping", "Books"),
            _txn("est", 2500.0, "DEBIT", "Taxes", "Federal Tax"),
            _txn("back", 400.0, "CREDIT", "Taxes", "Federal Tax"),
            _txn("land", 150.0, "DEBIT", "Taxes", "Property Tax")]
        self.sync(txns=rows)
        ent = entities.create_entity(
            self.conn, name="Fixture Studio", structure="sole_prop",
            business_start_date="2026-01-01")["id"]
        entities.assign_account(self.conn, "mx-ACT-1", ent)

        def figures():
            p = books.pnl(self.conn, ent, 2026)
            return (p["revenue"], p["operating_expenses"],
                    p["estimated_tax_paid"])
        self.assertEqual(figures(), (30000.0, 350.0, 2500.0))
        # rows stored before the payment was named, outside the pull's window
        for guid in ("est", "back", "land"):
            self._store_as_before(guid, "GOVERNMENT_AND_NON_PROFIT")
        self.sync(txns=[])
        self.assertEqual(figures(), (30000.0, 350.0, 2500.0))
        self.assertEqual(self.row("land")[:2],
                         ("GOVERNMENT_AND_NON_PROFIT", None))
        self.assertEqual(mx.repair_stored_categories(self.conn), 0)

    def test_a_tax_row_a_rule_or_a_person_placed_is_left_alone(self):
        self.sync(txns=[_txn("est", 2500.0, "DEBIT", "Taxes", "Federal Tax")])
        self._store_as_before("est", "GOVERNMENT_AND_NON_PROFIT", "rule_user")
        self.assertEqual(mx.repair_stored_categories(self.conn), 0)
        self.assertEqual(self.row("est"),
                         ("GOVERNMENT_AND_NON_PROFIT", None, "rule_user"))


class AccountKindTests(_Case):
    def test_a_line_of_credit_is_money_owed(self):
        line = {"guid": "ACT-2", "name": "Credit Line",
                "type": "LINE_OF_CREDIT", "balance": 20000.0,
                "available_balance": 30000.0}
        self.sync(accounts=[CHECKING, line])
        totals = reporting.account_totals(self.conn)
        self.assertEqual(totals["financial_total"], 5000)
        self.assertEqual(totals["loans_owed"], 20000)
        self.assertEqual(forecast.checking_pick(self.conn, {})[:2],
                         ("mx-ACT-1", 5000.0))

    def test_an_unknown_account_type_is_never_the_checking_account(self):
        odd = {"guid": "ACT-3", "name": "Odd", "type": "SOMETHING_NEW",
               "balance": 90000.0}
        self.sync(accounts=[CHECKING, odd])
        self.assertEqual(forecast.checking_pick(self.conn, {})[0],
                         "mx-ACT-1")
        self.assertNotEqual(reporting.asset_class(*self._kind("ACT-3")),
                            "Cash")

    def test_a_retirement_or_school_account_keeps_its_tax_treatment(self):
        # MX files every one of them under INVESTMENT; the pairs are its
        # subtype and the one Plaid sends for the same account
        same = {"PLAN_401_K": "401k", "PLAN_ROTH_401_K": "roth 401k",
                "PLAN_403_B": "403b", "PLAN_457": "457b", "IRA": "ira",
                "ROLLOVER_IRA": "ira", "ROTH_IRA": "roth ira",
                "PLAN_529": "529", "HSA": "hsa", "PENSION": "pension",
                "THRIFT_SAVINGS_PLAN": "thrift savings plan",
                "UNIFORM_TRANSFER_TO_MINORS_ACT": "utma",
                "BROKERAGE": "brokerage"}
        self.sync(accounts=[
            {"guid": mx_sub, "name": "Sample Account", "type": "INVESTMENT",
             "subtype": mx_sub, "balance": 1200.0} for mx_sub in same])
        for mx_sub, plaid_sub in same.items():
            with self.subTest(subtype=mx_sub):
                typ, sub = self._kind(mx_sub)
                self.assertEqual(typ, "investment")
                self.assertEqual(
                    retirement.bucket_of(typ, sub, "Sample Account"),
                    retirement.bucket_of("investment", plaid_sub,
                                         "Sample Account"))
                self.assertEqual(
                    reporting.asset_class(typ, sub),
                    reporting.asset_class("investment", plaid_sub))

    def test_every_mapped_subtype_is_one_the_projection_places(self):
        for mx_sub, sub in mx.INVESTMENT_SUBTYPES.items():
            got = retirement.bucket_of("investment", sub, "")
            if sub != "brokerage":
                self.assertNotEqual(got, "taxable", mx_sub)

    def test_an_investment_with_no_known_subtype_is_read_by_its_name(self):
        self.sync(accounts=[
            {"guid": g, "name": name, "type": typ, "subtype": sub,
             "balance": 1200.0} for g, name, typ, sub in (
                ("A", "Sample Rollover IRA", "INVESTMENT", None),
                ("B", "Sample 401(k) Plan", "INVESTMENT", "SOMETHING_NEW"),
                ("C", "Sample Growth", "INVESTMENT", None),
                ("D", "Sample Growth", "RETIREMENT", None))])
        self.assertEqual([self._kind(g)[1] for g in "ABCD"],
                         ["ira", "401k", "brokerage", "retirement"])

    def _kind(self, guid):
        r = self.conn.execute("SELECT type, subtype FROM accounts"
                              " WHERE id = %s", (f"mx-{guid}",)).fetchone()
        return r["type"], r["subtype"]

    def test_a_stored_type_is_corrected_unless_a_person_set_it(self):
        lines = [{"guid": g, "name": g, "type": "LINE_OF_CREDIT",
                  "balance": 700.0} for g in ("ACT-4", "ACT-5")]
        self.sync(accounts=lines)
        self.conn.execute("UPDATE accounts SET type='depository',"
                          " subtype='checking', type_user_set=(id='mx-ACT-5')")
        self.sync(accounts=lines)
        self.assertEqual(self._kind("ACT-4"), ("loan", "line of credit"))
        self.assertEqual(self._kind("ACT-5"), ("depository", "checking"))


if __name__ == "__main__":
    unittest.main()
