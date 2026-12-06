"""An answer on a paycheck series survives the ledger moving under it
(specs/w2-wages.md, "Before the W-2: what a series key is made of").

The household said whose job pay a series is. The same pay then arrives
under a new account id (a reconnect adopts the account onto a fresh link,
or a restore merges the archive's account onto the live one), or under a
new display name (the household renames the payer, the automatic merchant
clean-up renames it). None of that changes whose pay it is, so the answer
keeps counting and the question does not come back. Where the household's
records cannot prove the rows are the ones answered (the resolver set the
feed's name aside), the rows are asked again.
"""
import unittest

from oikonome.db import tenancy
from oikonome.engine import budget, merchant_dedup, paychecks
from oikonome.sync import adopt, export, restore

from .test_this_years_paychecks_close_the_wage_base import (
    PAYER, TODAY, _Household)
from .util import _admin_dsn, TEST_DB

LINE = "INVENTED PAYROLL DIR DEP"
# 14 checks of 3,100 by July 15
TOTAL = 43_400.0


def _plaid_checking(conn, item="it1", account="chk", *, token=None,
                    status="ok"):
    """The fixture checking account as a bank feed names it: an
    institution and a last four."""
    conn.execute("UPDATE items SET aggregator = 'plaid', institution_id ="
                 " 'ins_9', access_token = %s, status = %s WHERE id = %s",
                 (token, status, item))
    conn.execute("UPDATE accounts SET mask = '4321' WHERE id = %s",
                 (account,))


class _Answered(_Household):
    def setUp(self):
        super().setUp()
        _plaid_checking(self.conn, token="tok-live")
        self._regular(3_100.0, name=LINE, merchant=PAYER)
        self._answer_row("spouse")
        self.assertEqual(self._got(), TOTAL)

    def _answer_row(self, answer):
        (s,) = self._series()
        with budget.config_txn(self.conn) as cfg:
            got = paychecks.ss_stored(cfg)
            paychecks.place_answer(
                got, paychecks.series_members(self.conn, 2026, TODAY),
                s["key"], answer, shown=frozenset(s["members"]) or None)
            cfg[paychecks.SS_KEY] = got

    def _got(self, conn=None, who="spouse"):
        return paychecks.received(conn or self.conn, who, 2026,
                                  TODAY)["total"]

    def _row(self, conn=None):
        (s,) = paychecks.received(conn or self.conn, "spouse", 2026,
                                  TODAY)["listed"]
        return s


class AnAnswerSurvivesARenameTests(_Answered):
    def test_the_household_renaming_the_payer_keeps_the_answer(self):
        merchant_dedup.rename(self.conn, PAYER, "Invented Payroll Group")
        self.assertEqual(self._row()["name"], "Invented Payroll Group")
        self.assertEqual(self._row()["answer"], "spouse")
        self.assertEqual(self._got(), TOTAL)

    def test_the_merchant_clean_up_renaming_the_payer_keeps_the_answer(self):
        merchant_dedup.load_llm_map(self.conn,
                                    {PAYER: "Invented Payroll Services"})
        self.assertEqual(self._row()["name"], "Invented Payroll Services")
        self.assertEqual(self._got(), TOTAL)

    def test_the_resolver_setting_the_feed_name_aside_asks_again(self):
        """The resolver judged the feed's name wrong for these rows. The
        stored answer cannot prove which of them were on screen when it
        was given, so the rows wait and are asked again as they now
        show."""
        self.conn.execute(
            "UPDATE transactions SET merchant_name_set_aside ="
            " merchant_name, merchant_name = NULL WHERE id LIKE 'pay%%'")
        self.assertNotEqual(self._row()["name"], PAYER)
        self.assertIsNone(self._row()["answer"])
        self.assertEqual(self._got(), 0.0)


class _NoFeedName(_Answered):
    """Pay into a file-imported account: the feed names no merchant, so
    the row is the bank line's display payer."""
    LINE = "CEDAR ROW PAYROLL"

    def setUp(self):
        _Household.setUp(self)
        self._regular(3_100.0, name=self.LINE)
        self.conn.execute("UPDATE transactions SET merchant_name = NULL"
                          " WHERE id LIKE 'pay%%'")
        self._answer_row("spouse")
        self.assertEqual(self._got(), TOTAL)


class AnAnswerWithoutAFeedNameFollowsTheRenameJournalTests(_NoFeedName):
    def test_the_household_renaming_the_payer_keeps_the_answer(self):
        merchant_dedup.rename(self.conn, self.LINE, "Cedar Row Bakery")
        self.assertEqual(self._row()["name"], "Cedar Row Bakery")
        self.assertEqual(self._got(), TOTAL)

    def test_an_unjournalled_automatic_rename_asks_again(self):
        """The automatic clean-up keeps no journal of what a bank line
        showed as before, so nothing proves the renamed row is the pay that
        was answered: it is asked again, and counts for nobody meanwhile."""
        merchant_dedup.load_llm_map(self.conn,
                                    {self.LINE: "Cedar Row Bakery"})
        self.assertEqual(self._row()["name"], "Cedar Row Bakery")
        self.assertIsNone(self._row()["answer"])
        self.assertEqual(self._got(), 0.0)


class AnAnswerSurvivesAnAccountMoveTests(_Answered):
    def test_a_reconnect_adopting_the_account_keeps_the_answer(self):
        # the old link died; a fresh link of the same bank adopts the
        # account onto the id the bank gives it now
        self.conn.execute("UPDATE items SET access_token = NULL, status ="
                          " 'restored' WHERE id = 'it1'")
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_id,"
            " institution_name, status, access_token) VALUES ('new-item',"
            " 'plaid', 'ins_9', 'Test Bank', 'ok', 'tok-new')")
        out = adopt.adopt_accounts(
            self.conn, item_id="new-item", institution_id="ins_9",
            institution_name="Test Bank",
            incoming=[{"account_id": "chk-new", "mask": "4321",
                       "type": "depository"}])
        self.assertIn("chk", [o["old_account_id"] for o in out])
        self.assertFalse(self.conn.execute(
            "SELECT 1 FROM transactions WHERE account_id = 'chk'"
            " AND id LIKE 'pay%%'").fetchone())
        self.assertEqual(self._row()["answer"], "spouse")
        self.assertEqual(self._got(), TOTAL)


class AnAnswerSurvivesARestoreTests(_Answered):
    def _household_b(self):
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            tid = tenancy.create_tenant(admin, "pay-restore-b")
        finally:
            admin.close()
        b = tenancy.tenant_connect(tid)
        self.addCleanup(b.close)
        return b

    def test_a_restore_after_a_link_merging_the_account_keeps_it(self):
        """The old install answered and exported. The new household
        linked the same bank first, so the restore merges the archive's
        account onto the live one, under the live id."""
        self.conn.execute("UPDATE items SET access_token = NULL WHERE"
                          " id = 'it1'")
        archive = export.build_zip(self.conn)
        b = self._household_b()
        b.execute(
            "INSERT INTO items (id, aggregator, institution_id,"
            " institution_name, status, access_token) VALUES ('live-item',"
            " 'plaid', 'ins_9', 'Test Bank', 'ok', 'tok-b')")
        b.execute("INSERT INTO accounts (id, item_id, name, type, subtype,"
                  " mask) VALUES ('chk-live', 'live-item', 'Checking',"
                  " 'depository', 'checking', '4321')")
        restore.restore_zip(b, archive)
        self.assertEqual([r["id"] for r in b.execute(
            "SELECT id FROM accounts WHERE mask = '4321'").fetchall()],
            ["chk-live"])
        self.assertEqual(self._row(b)["answer"], "spouse")
        self.assertEqual(self._got(b), TOTAL)

    def test_a_restore_filing_rows_under_a_moved_account_keeps_it(self):
        """The new household already moved the archive's account id onto
        another (an earlier adoption), so the restore files the archive's
        rows under the account they moved to."""
        archive = export.build_zip(self.conn)
        b = self._household_b()
        b.execute(
            "INSERT INTO items (id, aggregator, institution_id,"
            " institution_name, status, access_token) VALUES ('it1',"
            " 'plaid', 'ins_9', 'Test Bank', 'ok', 'tok-b')")
        b.execute("INSERT INTO accounts (id, item_id, name, type, subtype,"
                  " mask) VALUES ('chk-moved', 'it1', 'Checking',"
                  " 'depository', 'checking', '4321')")
        b.execute("INSERT INTO account_adoptions (account_id,"
                  " old_account_id, item_id, reconciled_at) VALUES"
                  " ('chk-moved', 'chk', 'it1', now())")
        restore.restore_zip(b, archive)
        self.assertTrue(b.execute(
            "SELECT 1 FROM transactions WHERE account_id = 'chk-moved'"
            " AND id LIKE 'pay%%'").fetchone())
        self.assertEqual(self._row(b)["answer"], "spouse")
        self.assertEqual(self._got(b), TOTAL)


if __name__ == "__main__":
    unittest.main()
