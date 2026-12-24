"""A deposit MX filed as a transfer stays money nobody earned after a
person's merchant rule gives its merchant a spending category, as a Plaid
deposit does. The names MX sent are the record of it: MX rows carry no
Plaid category. Every name and figure is invented."""

import itertools
import unittest

from oikonome.engine import books, entities, reporting
from oikonome.engine.compat import jsonb
from oikonome.sync import mx

from .test_mx_categories_and_account_kinds import (DAY, _Case,
                                                   _txn)


class AnMxTransferInARuleRenamedIsStillNoIncome(_Case):
    def _rule(self, category):
        """What a person's merchant rule leaves on the merchant's rows."""
        self.conn.execute(
            "UPDATE transactions SET category_primary = %s, "
            "category_source = 'rule_user' WHERE id = 'mx:back'", (category,))

    def _income(self):
        return sum(float(r["amt"])
                   for r in reporting._income_by(self.conn, "month"))

    def test_money_sent_back_is_not_the_months_income(self):
        self.sync(txns=[
            _txn("pay", 2600.0, "CREDIT", "Income", "Paycheck"),
            _txn("back", 450.0, "CREDIT", "Transfer", "Transfer")])
        self.assertEqual(self._income(), 2600.0)
        self._rule("GENERAL_SERVICES")
        self.assertEqual(self._income(), 2600.0)
        # the person's own word on the row still counts
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'INCOME' WHERE id = 'mx:back'")
        self.assertEqual(self._income(), 3050.0)

    def test_an_owners_deposit_is_neither_revenue_nor_a_refund(self):
        ent = entities.create_entity(
            self.conn, name="Example Studio", structure="sole_prop",
            business_start_date="2026-01-01")["id"]
        self.sync(txns=[
            _txn("client", 800.0, "CREDIT", "Income", "Income"),
            _txn("cost", 120.0, "DEBIT", "Business Services", "Shipping"),
            _txn("back", 6000.0, "CREDIT", "Transfer", "Transfer")])
        entities.assign_account(self.conn, "mx-ACT-1", ent)
        before = books.pnl(self.conn, ent)
        for category in ("GENERAL_SERVICES", "Studio money"):
            with self.subTest(category=category):
                self._rule(category)
                p = books.pnl(self.conn, ent)
                self.assertEqual(
                    (p["revenue"], p["operating_expenses"]),
                    (before["revenue"], before["operating_expenses"]))

    def test_the_stored_names_read_as_a_transfer_exactly_when_the_feed_did(
            self):
        self.sync()
        tops = (None, "Transfer", "Transfers", "Investments", "Income",
                "Shopping", "Uncategorized", " transfer ")
        cats = (None, "", "Transfer", "Internal Transfer",
                "Credit Card Payment", "Mortgage Payment",
                "Transfer for Cash Spending", "Dividend & Cap Gains", "Buy",
                "Deposit", "Paycheck", "Reimbursement", "Clothing")
        want = {}
        for i, (top, cat, amount) in enumerate(
                itertools.product(tops, cats, (-40.0, 40.0))):
            if cat == "Paycheck" and top != "Income":
                continue        # MX files it under Income alone
            primary, _d = mx._category(cat, top, amount)
            want[f"mx:{i}"] = (primary if primary in (
                "TRANSFER_IN", "TRANSFER_OUT") else None, top, cat, amount)
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, "
                "name, raw, pending, removed) "
                "VALUES (%s, 'mx-ACT-1', %s, %s, 'row', %s, 0, 0)",
                (f"mx:{i}", DAY, amount,
                 jsonb({"top_level_category": top, "category": cat})))
        got = {r["id"]: r["o"] for r in self.conn.execute(
            f"SELECT t.id, {reporting.ORIGINAL_CAT} AS o "
            "FROM transactions t WHERE t.id = ANY(%s)",
            (list(want),)).fetchall()}
        for i, (primary, *names) in want.items():
            self.assertEqual(got[i], primary, names)

    def test_a_row_another_source_wrote_is_not_read_by_mx_names(self):
        self.sync()
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name, "
            "raw, pending, removed) VALUES ('csv:1', 'mx-ACT-1', %s, -40, "
            "'row', %s, 0, 0)",
            (DAY, jsonb({"top_level_category": "Transfer"})))
        self.assertIsNone(self.conn.execute(
            f"SELECT {reporting.ORIGINAL_CAT} AS o FROM transactions t "
            "WHERE t.id = 'csv:1'").fetchone()["o"])


if __name__ == "__main__":
    unittest.main()
