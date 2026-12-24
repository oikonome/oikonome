"""Loan proceeds are money borrowed, never money earned.

The aggregator files a loan or a cash advance paid into an account under
its own primary, LOAN_DISBURSEMENTS. The household's income leaves it out
the way it leaves a transfer out, and a business's books count it neither
as gross receipts nor as the owner's own money put in. A payment on a
business loan that comes back reverses the payment; it is no sale.

Figures and names are invented.
"""
import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import (books, budget, entities, equity, reporting,
                             selfemploy)
from oikonome.engine.compat import jsonb

from .util import (TEST_DB, _admin_dsn, _ensure_db, add_txn, make_db,
                   seed_accounts, write_config)

LOAN = "LOAN_DISBURSEMENTS"


def _original(conn, txn_id: str, primary: str) -> None:
    """The row as the aggregator sent it: its own category in `raw`."""
    conn.execute("UPDATE transactions SET raw = %s WHERE id = %s",
                 (jsonb({"personal_finance_category": {"primary": primary}}),
                  txn_id))


class HouseholdIncome(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        add_txn(self.conn, dt.date(2026, 6, 5), -2400.0, "EXAMPLE CO PAYROLL",
                account="chk", primary="INCOME", detailed="INCOME_WAGES",
                txn_id="pay")
        add_txn(self.conn, dt.date(2026, 6, 9), -8000.0, "NORTHWIND LENDING",
                account="chk", primary=LOAN,
                detailed="LOAN_DISBURSEMENTS_PERSONAL", txn_id="loan")
        _original(self.conn, "loan", LOAN)

    def _in(self) -> float:
        return reporting.flows(self.conn, start=dt.date(2026, 6, 1),
                               end=dt.date(2026, 7, 1))["in"]

    def test_a_personal_loan_deposit_is_not_income(self):
        self.assertEqual(self._in(), 2400.0)
        years, months = reporting._income_year_month(self.conn)
        self.assertEqual(months, {"2026-06": 2400.0})

    def test_the_budgets_money_in_leaves_it_out_too(self):
        rows = budget._inflow_rows(self.conn, dt.date(2026, 6, 1),
                                  dt.date(2026, 7, 1))
        self.assertEqual([r["txn_id"] for r in rows], ["pay"])

    def test_a_merchant_rule_on_the_lender_does_not_make_it_income(self):
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'GENERAL_SERVICES' WHERE id = 'loan'")
        self.assertEqual(self._in(), 2400.0)

    def test_a_person_who_says_it_is_income_is_believed(self):
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'INCOME' WHERE id = 'loan'")
        self.assertEqual(self._in(), 10400.0)


class BusinessBooks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.addCleanup(admin.close)
        self.conn = tenancy.tenant_connect(str(tenancy.create_tenant(
            admin, f"loan-{uuid.uuid4().hex[:8]}")))
        self.addCleanup(self.conn.close)
        seed_accounts(self.conn)
        self.eid = entities.create_entity(
            self.conn, name="Harbor Lane Studio", structure="sole_prop",
            business_start_date="2025-01-01")["id"]
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('biz','it1','Biz Checking',"
            "'depository','checking',4000)")
        entities.assign_account(self.conn, "biz", self.eid)
        add_txn(self.conn, dt.date(2026, 3, 2), -12000.0, "CLIENT PAYMENT",
                account="biz", primary="INCOME", txn_id="rev")

    def _estimate(self) -> dict:
        return selfemploy.estimated_tax(self.conn, self.eid, 2026,
                                        today=dt.date(2026, 7, 15))

    def _borrow(self):
        add_txn(self.conn, dt.date(2026, 4, 6), -30000.0, "NORTHWIND LENDING",
                account="biz", primary=LOAN,
                detailed="LOAN_DISBURSEMENTS_OTHER_DISBURSEMENT",
                txn_id="loan")
        _original(self.conn, "loan", LOAN)

    def _row(self, txn_id: str) -> dict:
        return next(t for t in books.entity_transactions(
            self.conn, self.eid, None) if t["id"] == txn_id)

    def test_a_business_loan_is_neither_receipts_nor_taxed(self):
        before = self._estimate()
        self._borrow()
        p = books.pnl(self.conn, self.eid, 2026)
        self.assertEqual(p["revenue"], 12000.0)
        self.assertEqual(p["net_operating"], 12000.0)
        after = self._estimate()
        for k in ("total_estimated", "quarterly", "next_payment"):
            self.assertEqual(after[k], before[k], k)

    def test_a_business_loan_is_not_offered_as_the_owners_contribution(self):
        self._borrow()
        row = self._row("loan")
        self.assertEqual(row["role"], "loan_in")
        self.assertEqual(row["ledger_line"],
                         "Loan proceeds — borrowed, not income")
        rows = books.entity_transactions(self.conn, self.eid, None)
        self.assertEqual(books.owner_transfers(rows), [])
        self.assertEqual(books.unrecorded_owner_money(rows), 0.0)
        with self.assertRaises(ValueError):
            equity.record_owner_transfer(self.conn, self.eid, "loan")

    def test_a_merchant_rule_on_the_lender_does_not_make_it_receipts(self):
        self._borrow()
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'GENERAL_SERVICES' WHERE id = 'loan'")
        p = books.pnl(self.conn, self.eid, 2026)
        self.assertEqual(p["revenue"], 12000.0)
        self.assertEqual(p["net_operating"], 12000.0)

    def test_the_owners_own_word_for_the_deposit_wins(self):
        self._borrow()
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'INCOME' WHERE id = 'loan'")
        self.assertEqual(self._row("loan")["role"], "revenue")
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'TRANSFER_IN' WHERE id = 'loan'")
        self.assertEqual(self._row("loan")["role"], "owner_in")

    def test_a_loan_payment_that_comes_back_reverses_the_payment(self):
        for tid, day, amt in (("p1", 5, 700.0), ("p2", 8, -700.0)):
            add_txn(self.conn, dt.date(2026, 5, day), amt, "VAN LOAN PMT",
                    account="biz", primary="LOAN_PAYMENTS",
                    detailed="LOAN_PAYMENTS_CAR_PAYMENT", txn_id=tid)
        p = books.pnl(self.conn, self.eid, 2026)
        self.assertEqual(p["revenue"], 12000.0)
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertEqual(self._row("p2")["role"], "refund")


if __name__ == "__main__":
    unittest.main()
