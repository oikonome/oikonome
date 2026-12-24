"""Money moving between the owner's own accounts is a transfer.

A withdrawal from the household's own brokerage into its own checking
arrives as a bare ACH descriptor, and the aggregator stamps it
INCOME / INCOME_CONTRACTOR. The FLOW-GUARD then bars seed/LLM from ever
revisiting a flow row, so a wrong INCOME is permanent and has to be
corrected by hand on every occurrence.

The signal is structural: the aggregator names a `financial_institution`
counterparty, and the instance already knows which institutions the owner
banks with. These tests pin both halves — that it fires on the owner's own
investment institution, and that it stays off everything else.
"""

import unittest

from oikonome.engine import llm_categorize
from oikonome.engine.compat import as_date, jsonb

from .util import make_db


def counterparty(name, kind="financial_institution"):
    return {"counterparties": [{"name": name, "type": kind,
                                "confidence_level": "VERY_HIGH"}]}


class OwnTransferTests(unittest.TestCase):
    def setUp(self):
        # make_db already seeds item 'it1' ("Test Bank") with a depository
        # 'chk' and a credit 'card' — that IS the depository-only institution
        # this pass must stay off, so it is reused rather than rebuilt.
        # Only the investment side needs adding.
        self.conn = make_db()
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_name, status) "
            "VALUES ('i_inv','plaid','Northwind Brokerage','ok')")
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype) "
            "VALUES ('inv','i_inv','Northwind Autoportfolio',"
            "'investment','brokerage')")

    def tearDown(self):
        self.conn.close()

    def _txn(self, tid, amount, name, raw, *, primary="INCOME",
             account="chk", override=None):
        self.conn.execute(
            """INSERT INTO transactions (id, account_id, date, amount, name,
                   merchant_name, category_primary, category_override,
                   pending, removed, raw)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,0,0,%s)""",
            (tid, account, as_date("2026-07-30"), amount, name, name,
             primary, override, jsonb(raw)))
        return tid

    def _cat(self, tid):
        return self.conn.execute(
            "SELECT category_primary FROM transactions WHERE id=%s",
            (tid,)).fetchone()["category_primary"]

    # ---- the defect ----------------------------------------------------

    def test_withdrawal_from_own_brokerage_is_a_transfer_not_income(self):
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        self.assertEqual(1, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("TRANSFER_IN", self._cat("w1"))

    def test_direction_follows_the_sign(self):
        """The SAME descriptor appears on money going out and money coming
        back. One rule, direction by sign."""
        self._txn("out", 5000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"),
                  primary="GENERAL_MERCHANDISE")
        self._txn("in", -5000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        llm_categorize.own_transfer_classify(self.conn)
        self.assertEqual("TRANSFER_OUT", self._cat("out"))
        self.assertEqual("TRANSFER_IN", self._cat("in"))

    def test_institution_naming_differences_still_match(self):
        """An item may say "Northwind Brokerage" where the aggregator says
        "Northwind Brokerage Inc." Compare on letters and digits with corporate
        suffixes dropped."""
        self.conn.execute(
            "UPDATE items SET institution_name='Northwind Brokerage Inc.' "
            "WHERE id='i_inv'")
        self._txn("w1", -2000, "NB", counterparty("Northwind Brokerage"))
        llm_categorize.own_transfer_classify(self.conn)
        self.assertEqual("TRANSFER_IN", self._cat("w1"))

    # ---- what it must NOT touch ----------------------------------------

    def test_user_override_is_sacred(self):
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"), override="INCOME")
        llm_categorize.own_transfer_classify(self.conn)
        self.assertEqual(
            "INCOME", self.conn.execute(
                "SELECT category_override FROM transactions WHERE id='w1'"
            ).fetchone()["category_override"])

    def test_card_payment_to_an_own_institution_stays_a_card_payment(self):
        """Counterparty is the owner's OWN investment institution, so the
        only thing keeping this row put is the LOAN_PAYMENTS guard."""
        self._txn("p1", 400, "NORTHWIND BRKRG ACH-AUTOPAY-0000",
                  counterparty("Northwind Brokerage"),
                  primary="LOAN_PAYMENTS")
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("LOAN_PAYMENTS", self._cat("p1"))

    def test_the_banks_own_fee_and_interest_are_not_transfers(self):
        """One institution with the checking and a brokerage account names
        itself on the overdraft fee it charges and the interest it pays.
        Neither is the owner's money moving: the fee is spending and the
        interest is income, whatever a merchant rule has filed them under
        since."""
        rows = (("fee", 35, "OVERDRAFT FEE", "BANK_FEES",
                 "BANK_FEES_OVERDRAFT_FEES"),
                ("int", -12, "INTEREST PAID", "INCOME",
                 "INCOME_INTEREST_EARNED"))
        for tid, amount, name, primary, detailed in rows:
            for ruled in (False, True):
                self._txn(f"{tid}{ruled}", amount, name,
                          counterparty("Northwind Brokerage"),
                          primary="GENERAL_SERVICES" if ruled else primary)
                self.conn.execute(
                    "UPDATE transactions SET category_detailed=%s, "
                    "category_plaid=%s, category_plaid_detailed=%s "
                    "WHERE id=%s", (None if ruled else detailed, primary,
                                    detailed, f"{tid}{ruled}"))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual(["BANK_FEES", "INCOME", "GENERAL_SERVICES"],
                         [self._cat(t) for t in ("feeFalse", "intFalse",
                                                 "feeTrue")])

    def test_depository_only_institution_does_not_match(self):
        """A bonus from your own BANK is real income — the fixture's "Test
        Bank" holds depository + credit but no investment account, so it must
        not be swept into a transfer. A genuine account credit belongs in
        INCOME, and this guard is what keeps it there."""
        self._txn("b1", -100, "Test Bank Bonus", counterparty("Test Bank"))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("INCOME", self._cat("b1"))

    def test_unrelated_institution_does_not_match(self):
        """Fabrikam Securities is a financial institution, but not one of
        the owner's."""
        self._txn("f1", -900, "FABRIKAM SECURITIES",
                  counterparty("Fabrikam Securities"))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("INCOME", self._cat("f1"))

    def test_non_institution_counterparty_does_not_match(self):
        """A merchant that happens to share a name is not an institution."""
        self._txn("m1", -60, "NORTHWIND GIFT SHOP",
                  counterparty("Northwind Brokerage", kind="merchant"))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("INCOME", self._cat("m1"))

    def test_no_counterparties_does_not_match(self):
        self._txn("n1", -2000, "NORTHWIND BRKRG ACH-XFER-0000", {})
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual("INCOME", self._cat("n1"))

    def test_archived_item_does_not_make_an_institution_yours(self):
        self.conn.execute(
            "UPDATE items SET status='archived' WHERE id='i_inv'")
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))

    def test_only_the_bank_side_is_rewritten(self):
        """The investment account's own internal rows are the importer's
        business, not this pass's."""
        self._txn("i1", -120, "NORTHWIND BRKRG ACH-SELL-0000",
                  counterparty("Northwind Brokerage"), account="inv")
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))

    def test_idempotent(self):
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        self.assertEqual(1, llm_categorize.own_transfer_classify(self.conn))
        self.assertEqual(0, llm_categorize.own_transfer_classify(self.conn))

    def _labelled(self, tid, amount, label, detailed, *, stamped=False):
        """A row the bank labels a fee or interest, naming the brokerage;
        `stamped`: filed as a transfer all the same, as it once was."""
        self._txn(tid, amount, "NORTHWIND BRKRG 0000",
                  {**counterparty("Northwind Brokerage"),
                   "personal_finance_category": {"primary": label,
                                                 "detailed": detailed}},
                  primary=label)
        self.conn.execute(
            "UPDATE transactions SET category_detailed = %s,"
            " category_plaid = %s, category_plaid_detailed = %s,"
            " category_source = 'plaid' WHERE id = %s",
            (detailed, label, detailed, tid))
        if stamped:
            self.conn.execute(
                "UPDATE transactions SET category_primary = CASE WHEN "
                "amount < 0 THEN 'TRANSFER_IN' ELSE 'TRANSFER_OUT' END, "
                "category_detailed = NULL, category_source = 'flow' "
                "WHERE id = %s", (tid,))

    def test_a_fee_and_interest_filed_as_transfers_are_filed_again(self):
        self._labelled("fee", 35, "BANK_FEES", "BANK_FEES_OVERDRAFT_FEES",
                       stamped=True)
        self._labelled("int", -4.1, "INCOME", "INCOME_INTEREST_EARNED",
                       stamped=True)
        self._labelled("hand", 12, "BANK_FEES", "BANK_FEES_ATM_FEES",
                       stamped=True)
        self.conn.execute("UPDATE transactions SET category_override = "
                          "'TRANSFER_OUT' WHERE id = 'hand'")
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        for _ in range(2):
            llm_categorize.categorize_new(self.conn)
            self.assertEqual("BANK_FEES", self._cat("fee"))
            self.assertEqual("INCOME", self._cat("int"))
            self.assertEqual("TRANSFER_OUT", self._cat("hand"))
            self.assertEqual("TRANSFER_IN", self._cat("w1"))
        self.assertEqual("INCOME_INTEREST_EARNED", self.conn.execute(
            "SELECT category_detailed AS d FROM transactions WHERE id='int'"
        ).fetchone()["d"])

    def test_a_label_gives_way_to_the_other_half_of_the_transfer(self):
        """A withdrawal the bank calls interest is a transfer when the
        brokerage's own ledger shows the same money leaving."""
        self._labelled("wd", -2000, "INCOME", "INCOME_INTEREST_EARNED")
        self._labelled("int", -4.1, "INCOME", "INCOME_INTEREST_EARNED")
        self._txn("leg", 2000, "WITHDRAWAL TO CHECKING", {},
                  primary="TRANSFER_OUT", account="inv")
        for _ in range(2):
            llm_categorize.own_transfer_classify(self.conn)
            self.assertEqual("TRANSFER_IN", self._cat("wd"))
            self.assertEqual("INCOME", self._cat("int"))

    def test_a_dividend_of_the_same_size_is_no_other_half(self):
        self._labelled("fee", 35, "BANK_FEES", "BANK_FEES_OVERDRAFT_FEES")
        self._txn("div", -35, "DIVIDEND", {}, primary="INCOME",
                  account="inv")
        llm_categorize.own_transfer_classify(self.conn)
        self.assertEqual("BANK_FEES", self._cat("fee"))

    def test_runs_inside_the_sync_pass(self):
        self._txn("w1", -2000, "NORTHWIND BRKRG ACH-XFER-0000",
                  counterparty("Northwind Brokerage"))
        stats = llm_categorize.categorize_new(self.conn)
        self.assertEqual(1, stats["own_transfers"])
        self.assertEqual("TRANSFER_IN", self._cat("w1"))


if __name__ == "__main__":
    unittest.main()
