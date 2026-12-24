"""Retirement saving is new money, and each account is in its real bucket.

What breaks if these fail: a Roth conversion or a rollover between the
household's own accounts reads as a year of new saving and every
projection turns rosy; a young plan ledger is averaged over calendar
months it barely touched and understates saving; a bank account named
"Traditional Savings" is projected as a 401(k); an annuity is drawn with
a capital-gains haircut; a restored Social Security estimate near the
float ceiling makes the Retirement page fail on every load
(specs/retirement-figures.md).
"""

import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import retirement as retire

from .util import _ensure_db, add_txn, seed_accounts, write_config

PW = "a-long-test-passphrase"
TODAY = dt.date(2026, 11, 24)


class BucketOf(unittest.TestCase):
    def test_a_bank_account_is_cash_whatever_its_name(self):
        for name in ("Traditional Savings", "Traditional Checking",
                     "Roth Street Credit Union Savings"):
            with self.subTest(name=name):
                self.assertEqual(
                    retire.bucket_of("depository", "savings", name), "cash")
        self.assertEqual(retire.bucket_of("depository", "hsa", "Health"),
                         "td")

    def test_an_ira_held_at_a_bank_is_retirement_money(self):
        # a credit union's IRA share or IRA CD is typed as a bank account
        for name, sub, want in (("Traditional IRA Share", "savings", "td"),
                                ("IRA Savings", "savings", "td"),
                                ("Roth IRA CD", "cd", "roth"),
                                ("Roth Ira Share", "savings", "roth")):
            with self.subTest(name=name):
                self.assertEqual(retire.bucket_of("depository", sub, name),
                                 want)
        # "iras" or "Mirage" are not the word
        self.assertEqual(
            retire.bucket_of("depository", "savings", "Mirage Savings"),
            "cash")

    def test_roth_in_a_name_is_a_word(self):
        self.assertEqual(
            retire.bucket_of("investment", "brokerage", "Brothers Fund"),
            "taxable")
        self.assertEqual(
            retire.bucket_of("investment", None, "My Roth401k"), "roth")
        self.assertEqual(
            retire.bucket_of("investment", None, "Traditional IRA"), "td")

    def test_annuities_and_foreign_pre_tax_plans_are_tax_deferred(self):
        for sub in ("fixed annuity", "variable annuity", "other annuity",
                    "health reimbursement arrangement", "rrsp", "rrif",
                    "lira", "lif", "lrif", "lrsp", "prif", "rlif", "sipp"):
            with self.subTest(sub=sub):
                self.assertEqual(retire.bucket_of("investment", sub, "Plan"),
                                 "td")
        self.assertEqual(retire.bucket_of("investment", "tfsa", "Plan"),
                         "roth")
        self.assertIsNone(retire.bucket_of("investment", "rdsp", "Plan"))


class _Household(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)
        cls.client.post("/api/signup", data={
            "email": f"newmoney-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.conn.execute("DELETE FROM transactions")
        self.conn.execute("DELETE FROM accounts")
        seed_accounts(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES "
            "('ira','it1','Rollover IRA','investment','ira',60000),"
            "('rira','it1','Roth IRA','investment','roth',20000),"
            "('old','it1','Old Workplace 401K','investment','401k',90000),"
            "('sav','it1','Traditional Savings','depository','savings',"
            "15000)")
        write_config(self.conn, birthdate="1980-03-01",
                     ret_wizard_answers=None)

    def tearDown(self):
        self.conn.close()

    def move(self, day, amount, src, dst, src_name="Transfer out",
             dst_name="Transfer in",
             detailed="TRANSFER_IN_ACCOUNT_TRANSFER"):
        add_txn(self.conn, day, amount, src_name, account=src,
                primary="TRANSFER_OUT",
                detailed="TRANSFER_OUT_ACCOUNT_TRANSFER")
        add_txn(self.conn, day + dt.timedelta(days=1), -amount, dst_name,
                account=dst, primary="TRANSFER_IN", detailed=detailed)

    def saving(self):
        return retire.ledger_saving(self.conn, TODAY)


class SavingIsNewMoney(_Household):
    def setUp(self):
        super().setUp()
        # the ledger is older than a year, so the average is over 12 months
        add_txn(self.conn, TODAY - dt.timedelta(days=500), 10.0, "Fee",
                account="ira", primary="TRANSFER_OUT",
                detailed="TRANSFER_OUT_ACCOUNT_TRANSFER")

    def test_a_backdoor_roth_counts_its_contribution_once(self):
        self.move(TODAY - dt.timedelta(days=60), 6000.0, "chk", "ira",
                  detailed="TRANSFER_IN_DEPOSIT")
        self.move(TODAY - dt.timedelta(days=50), 6000.0, "ira", "rira")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def _mx(self, n, amount, name, category, top, account="ira"):
        """A row as the MX sync stores it: no detailed code, its own names
        in raw."""
        from oikonome.engine.compat import jsonb
        from oikonome.sync import mx
        primary, detailed = mx._category(category, top, amount, name)
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name,"
            " category_primary, category_detailed, pending, removed, raw)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,0,0,%s)",
            (f"mx:TRN-{n}", account, TODAY - dt.timedelta(days=15 + 30 * n),
             amount, name, primary, detailed,
             jsonb({"category": category, "top_level_category": top})))

    def test_deposits_mx_names_without_a_detail_are_saving(self):
        for n in range(12):
            cat, top, name = (("Transfer", "Transfer", "ACH credit"),
                              ("Deposit", "Investments", "Funds received"),
                              ("Investments", "Investments",
                               "Employee contribution"))[n % 3]
            self._mx(n, -400.0, name, cat, top)
        self.assertEqual(self.saving()["td_monthly"], 400.0)

    def test_a_security_sold_inside_an_mx_plan_is_not_saving(self):
        self._mx(1, -9000.0, "Index fund", "Sell", "Investments")
        self._mx(2, -40.0, "Index fund", "Dividend & Cap Gains",
                 "Investments")
        self._mx(3, -7000.0, "Rollover from old plan", "Transfer",
                 "Transfer")
        self.assertIsNone(self.saving())

    def _row(self, days_ago, amount, name, account="ira", feed="plaid"):
        """One posted transfer row on `account`, as either feed stores it."""
        from oikonome.engine.compat import jsonb
        way = "IN" if amount < 0 else "OUT"
        add_txn(self.conn, TODAY - dt.timedelta(days=days_ago), amount, name,
                account=account, primary=f"TRANSFER_{way}",
                detailed=(None if feed == "mx"
                          else f"TRANSFER_{way}_ACCOUNT_TRANSFER"),
                txn_id=f"{feed}:{days_ago}-{account}-{amount}")
        if feed == "mx":
            self.conn.execute(
                "UPDATE transactions SET raw = %s WHERE id = %s",
                (jsonb({"category": "Transfer",
                        "top_level_category": "Transfer"}),
                 f"mx:{days_ago}-{account}-{amount}"))

    def _nothing_new(self, *rows):
        for feed in ("plaid", "mx"):
            with self.subTest(feed=feed, rows=rows[0]):
                self.conn.execute("DELETE FROM transactions WHERE name <>"
                                  " 'Fee'")
                for r in rows:
                    self._row(*r, feed=feed)
                self.assertIsNone(self.saving())

    def test_a_deposit_named_as_a_transfer_of_assets_is_not_saving(self):
        for name in ("ACCOUNT TRANSFER ACAT IN", "Transfer of assets",
                     "TRUSTEE TO TRUSTEE", "Roth recharacterization"):
            self._nothing_new((60, -50000.0, name))

    def test_a_contribution_that_names_a_move_is_saving(self):
        self._row(60, -6000.0, "Trustee to trustee contribution")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def test_an_outflow_explains_one_deposit(self):
        # one withdrawal, and the same amount into each of two others
        self._row(61, 6000.0, "Withdrawal", "old")
        self._row(60, -6000.0, "Deposit", "ira")
        self._row(60, -6000.0, "Deposit", "rira")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def test_a_fee_is_nobodys_partner(self):
        self._row(61, 120.0, "Plan: Fee", "old")
        self._row(60, -120.0, "Deposit", "ira")
        self.assertEqual(self.saving()["monthly"], 10.0)

    def test_a_rollover_the_feed_files_under_investments_is_not_saving(self):
        self.move(TODAY - dt.timedelta(days=60), 6000.0, "old", "ira",
                  src_name="Withdrawal")
        self.conn.execute(
            "UPDATE transactions SET category_detailed ="
            " 'TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS'"
            " WHERE account_id = 'old'")
        self.assertIsNone(self.saving())

    def test_a_contribution_that_paid_for_a_buy_is_saving(self):
        # every month: money in, and the fund it bought the next day; the
        # other account buys for the same amount, which is no partner either
        for feed in ("plaid", "mx"):
            with self.subTest(feed=feed):
                self.conn.execute("DELETE FROM transactions WHERE name <>"
                                  " 'Fee'")
                for m in range(12):
                    self._row(20 + 30 * m, -500.0, "Contribution", feed=feed)
                    self._row(19 + 30 * m, 500.0, "Buy index fund", feed=feed)
                    self._row(20 + 30 * m, 500.0, "Purchase", "rira",
                              feed=feed)
                self.assertEqual(self.saving()["monthly"], 500.0)

    def test_an_account_transfer_from_checking_is_saving(self):
        self.move(TODAY - dt.timedelta(days=60), 2400.0, "chk", "ira",
                  dst_name="ACCOUNT TRANSFER")
        self.assertEqual(self.saving()["monthly"], 200.0)

    def test_a_contribution_converted_days_later_is_saved_once(self):
        # the bank it came from is not linked
        self._row(60, -6000.0, "Contribution")
        self.move(TODAY - dt.timedelta(days=53), 6000.0, "ira", "rira")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def test_a_linked_rollover_is_not_saving(self):
        self.move(TODAY - dt.timedelta(days=90), 150000.0, "old", "ira",
                  detailed="TRANSFER_IN_INVESTMENT_AND_RETIREMENT_FUNDS")
        self.assertIsNone(self.saving())

    def test_a_rollover_from_an_unlinked_plan_is_not_saving(self):
        add_txn(self.conn, TODAY - dt.timedelta(days=90), -150000.0,
                "Direct Rollover Deposit", account="ira",
                primary="TRANSFER_IN", detailed="TRANSFER_IN_DEPOSIT")
        add_txn(self.conn, TODAY - dt.timedelta(days=80), -2400.0,
                "Contribution", account="ira", primary="TRANSFER_IN",
                detailed="TRANSFER_IN_DEPOSIT")
        self.assertEqual(self.saving()["monthly"], 200.0)

    def test_saving_routed_through_the_brokerage_is_saving(self):
        # checking -> brokerage -> Roth IRA: the brokerage deposit is not
        # retirement saving, so the Roth deposit is where it is counted
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES "
            "('brk','it1','Brokerage','investment','brokerage',30000)")
        for m in range(12):
            d = TODAY - dt.timedelta(days=15 + 30 * m)
            self.move(d, 500.0, "chk", "brk")
            self.move(d + dt.timedelta(days=1), 500.0, "brk", "rira",
                      detailed="TRANSFER_IN_DEPOSIT")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def test_an_unrelated_transfer_out_does_not_cancel_a_contribution(self):
        # the contribution's own partner is checking; a same-amount wire
        # out of the brokerage that same week is some other money
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES "
            "('brk','it1','Brokerage','investment','brokerage',30000)")
        for m in range(12):
            d = TODAY - dt.timedelta(days=15 + 30 * m)
            self.move(d, 500.0, "chk", "rira", detailed="TRANSFER_IN_DEPOSIT")
            add_txn(self.conn, d, 500.0, "Wire out", account="brk",
                    primary="TRANSFER_OUT",
                    detailed="TRANSFER_OUT_ACCOUNT_TRANSFER")
        self.assertEqual(self.saving()["monthly"], 500.0)

    def test_a_move_into_traditional_savings_is_not_retirement_saving(self):
        self.move(TODAY - dt.timedelta(days=30), 1200.0, "chk", "sav")
        self.assertIsNone(self.saving())


_MONTHS = [20 + 30 * m for m in range(12)]
_WEEKS = [5 + 7 * i for i in range(51)]
_FORTNIGHTS = [5 + 14 * i for i in range(26)]
_FUND = "Investments"          # MX's category of a buy named by its fund


def _each(days, *rows):
    """`rows` (account, days before, amount, name[, MX category]) on each
    of `days` ago."""
    return [(a, d + o, amt, name, *cat) for d in days
            for a, o, amt, name, *cat in rows]


# A year of one invented household each: its name, a floor the monthly
# figure must not fall below (when lower than the truth), what is true, what
# the rule reads (None = the truth), and its rows. The two feeds read alike,
# but for a sale and a dividend, which MX names and Plaid files as deposits:
# there the figure is (Plaid, MX).
HOUSEHOLDS = [
    ("401k, each payday", 650, 650, None,
     _each(_FORTNIGHTS, ("old", 0, -300, "EMPLOYEE CONTRIBUTION"))),
    ("401k and match, one fund bought next day", 975, 975, None,
     _each(_FORTNIGHTS, ("old", 0, -300, "EMPLOYEE CONTRIBUTION"),
           ("old", 0, -150, "EMPLOYER MATCH"),
           ("old", -1, 450, "TARGET 2050 FUND", _FUND))),
    ("401k weekly, fund bought next day", 850, 850, None,
     _each(_WEEKS, ("old", 0, -200, "EMPLOYEE CONTRIBUTION"),
           ("old", -1, 200, "TARGET 2050 FUND", _FUND))),
    ("401k, fund bought four days later", 650, 650, None,
     _each(_FORTNIGHTS, ("old", 0, -300, "EMPLOYEE CONTRIBUTION"),
           ("old", -4, 300, "TARGET 2050 FUND", _FUND))),
    ("401k weekly, the buy says Buy", 850, 850, None,
     _each(_WEEKS, ("old", 0, -200, "EMPLOYEE CONTRIBUTION"),
           ("old", -1, 200, "TARGET 2050 FUND", "Buy"))),
    ("IRA monthly from linked checking", 500, 500, None,
     _each(_MONTHS, ("chk", 1, 500, "TO BROKERAGE"),
           ("ira", 0, -500, "ELECTRONIC FUNDS TRANSFER"))),
    ("IRA and Roth, funds bought, bank not linked", 0, 1000, None,
     _each(_MONTHS, *[r for a in ("ira", "rira") for r in (
         (a, 0, -500, "ACH DEPOSIT"),
         (a, -1, 500, "TOTAL RETURN FUND", _FUND))])),
    ("IRA and Roth, funds bought, bank linked", 1000, 1000, None,
     _each(_MONTHS, ("chk", 1, 500, "TO IRA"), ("chk", 1, 500, "TO ROTH"),
           *[r for a in ("ira", "rira") for r in (
               (a, 0, -500, "ACH DEPOSIT"),
               (a, -1, 500, "TOTAL MARKET FUND", _FUND))])),
    ("IRA monthly, ACCOUNT TRANSFER", 500, 500, None,
     _each(_MONTHS, ("ira", 0, -500, "ACCOUNT TRANSFER"))),
    ("IRA monthly, JOURNALED FUNDS", 500, 500, None,
     _each(_MONTHS, ("ira", 0, -500, "JOURNALED FUNDS"))),
    ("401k, CONTRIBUTION PURCHASE", 500, 500, None,
     _each(_MONTHS, ("old", 0, -500, "CONTRIBUTION PURCHASE"))),
    ("401k, BUY - EMPLOYEE CONTRIBUTION", 500, 500, None,
     _each(_MONTHS, ("old", 0, -500, "BUY - EMPLOYEE CONTRIBUTION"))),
    ("401k, a trustee's name in the payroll line", 500, 500, None,
     _each(_MONTHS, ("old", 0, -500, "PAYROLL CONTRIB EXAMPLE TRUSTEE"))),
    ("Roth conversion, linked", 0, 0, None,
     [("ira", 60, 7000, "TRANSFER"), ("rira", 60, -7000, "TRANSFER")]),
    ("HSA by payroll", 300, 300, None,
     _each(_MONTHS, ("hsa", 0, -300, "HSA PAYROLL DEPOSIT"))),
    ("Roth, one lump a year", 583.33, 583.33, None,
     [("rira", 200, -7000, "CASH CONTRIBUTION PRIOR YEAR")]),
    ("one spouse draws 500, the other adds 500", 500, 500, None,
     _each(_MONTHS, ("ira", 5, 500, "WITHDRAWAL"),
           ("rira", 0, -500, "ACH DEPOSIT"))),
    ("the same, the draw lands in checking", 500, 500, None,
     _each(_MONTHS, ("ira", 5, 500, "WITHDRAWAL"),
           ("chk", 4, -500, "ACH IN"), ("rira", 0, -500, "ACH DEPOSIT"))),
    ("transfer of assets by ACAT", 4166.67, 0, None,
     [("ira", 60, -50000, "ACCOUNT TRANSFER ACAT IN")]),
    ("IRA, two years in March, CONTRIBUTION", 1250, 1250, None,
     [("ira", 255, -15000, "CONTRIBUTION")]),
    ("the same from linked checking", 1250, 1250, None,
     [("chk", 256, 15000, "TO IRA"), ("ira", 255, -15000, "ACH DEPOSIT")]),
    ("the same, bank not linked", 1250, 1250, None,
     [("ira", 255, -15000, "ACH DEPOSIT")]),
    ("HSA, two years in March", 1441.67, 1441.67, None,
     [("hsa", 255, -17300, "HSA CONTRIBUTION")]),
    ("IRA past 50, a year-end lump", 716.67, 716.67, None,
     [("ira", 335, -8600, "CASH CONTRIBUTION CURRENT YEAR")]),
    ("401k monthly and a catch-up lump", 1166.67, 1166.67, None,
     _each(_MONTHS, ("old", 0, -500, "EMPLOYEE DEFERRAL"))
     + [("old", 330, -8000, "CATCH-UP")]),
    ("IRA, uninvested cash to a money fund", 500, 500, None,
     _each(_MONTHS, ("ira", 0, -500, "CONTRIBUTION"),
           ("ira", 0, 500, "BANK SWEEP PROGRAM"))),
    ("the same from linked checking, swept", 500, 500, None,
     _each(_MONTHS, ("chk", 1, 500, "TO IRA"),
           ("ira", 0, -500, "ELECTRONIC DEPOSIT"),
           ("ira", -1, 500, "SWEEP TO MONEY MARKET"))),
    ("401k, the feed calls the buy a transfer", 650, 650, None,
     _each(_FORTNIGHTS, ("old", 0, -300, "EMPLOYEE CONTRIBUTION"),
           ("old", -1, 300, "INDEX FUND ADMIRAL"))),
    ("after-tax 401k moved to Roth next day", 3000, 3000, None,
     _each(_MONTHS, ("old", 10, -3000, "AFTER-TAX CONTRIBUTION"),
           ("old", 1, 3000, "IN-SERVICE WITHDRAWAL"),
           ("rira", 0, -3000, "DEPOSIT"))),
    ("pension paid to checking", 0, 0, None,
     _each(_MONTHS, ("ret", 1, 2000, "PENSION PAYMENT"),
           ("chk", 0, -2000, "PENSION"))),
    ("both IRAs filled on one day", 1250, 1250, None,
     [("chk", 201, 7500, "IRA A"), ("chk", 201, 7500, "IRA B"),
      ("ira", 200, -7500, "EFT RECEIVED"),
      ("rira", 200, -7500, "EFT RECEIVED")]),
    ("SEP money in an account typed ira", 2500, 2500, None,
     [("ira", 200, -30000, "EMPLOYER CONTRIBUTION")]),
    ("IRA now and then, bank not linked", 350, 350, None,
     [("ira", 40, -1000, "ACH IN"), ("ira", 150, -2500, "ACH IN"),
      ("ira", 290, -700, "ACH IN")]),
    ("backdoor Roth", 625, 625, None,
     [("ira", 100, -7500, "CONTRIBUTION"), ("ira", 90, 7500, "TRANSFER"),
      ("rira", 90, -7500, "ROTH CONVERSION")]),
    ("IRA monthly, a bank account named for its interest", 500, 500, None,
     _each(_MONTHS, ("ira", 0, -500, "TRANSFER FROM INTEREST CHECKING"))),
    ("IRA monthly, FUND PURCHASE BY ACH", 500, 500, None,
     _each(_MONTHS, ("ira", 0, -500, "FUND PURCHASE BY ACH"))),
    ("the same from linked checking, FUND PURCHASE", 500, 500, None,
     _each(_MONTHS, ("chk", 1, 500, "TO IRA"),
           ("ira", 0, -500, "FUND PURCHASE BY ACH"))),
    ("backdoor Roth, five days on the way", 625, 625, None,
     [("ira", 100, -7500, "CONTRIBUTION"), ("ira", 95, 7500, "WITHDRAWAL"),
      ("rira", 90, -7500, "ROTH CONVERSION")]),
    ("backdoor Roth, the Roth not linked", 625, 625, None,
     [("ira", 100, -7500, "CONTRIBUTION"),
      ("ira", 95, 7500, "WITHDRAWAL")]),
    ("backdoor Roth, both legs on one day", 625, 625, None,
     [("ira", 100, -7500, "CONTRIBUTION"),
      ("ira", 95, 7500, "CONVERSION TO ROTH"),
      ("rira", 95, -7500, "ROTH CONVERSION")]),
    ("an employer's profit sharing", 1666.67, 1666.67, None,
     [("ret", 200, -20000, "EMPLOYER PROFIT SHARING")]),
    ("SEP by ACH, bank not linked", 2500, 2500, None,
     [("ira", 200, -30000, "ACH DEPOSIT")]),
    ("SEP by ACH, linked checking", 2500, 2500, None,
     [("chk", 201, 30000, "OUT"), ("ira", 200, -30000, "ACH DEPOSIT")]),
    ("HSA, the same sum withdrawn for care", 300, 300, None,
     _each(_MONTHS, ("hsa", 0, -300, "PAYROLL"),
           ("hsa", -4, 300, "WITHDRAWAL"))),
    ("an employer's part under another name", 433.33, 433.33, None,
     _each(_FORTNIGHTS, ("old", 0, -200, "SAFE HARBOR NONELECTIVE"))),
    ("ACAT IN", 25000, 0, None, [("ira", 60, -300000, "ACAT IN")]),
    ("ROLLOVER CONTRIBUTION, not linked", 0, 0, None,
     [("ira", 60, -90000, "ROLLOVER CONTRIBUTION")]),
    ("IRA to Roth on the same day, monthly", 0, 0, None,
     _each(_MONTHS, ("ira", 0, 600, "TRANSFER OUT"),
           ("rira", 0, -600, "TRANSFER IN"))),
    # these stay too high: only a guess would tell them from saving, and the
    # guesses read ordinary savers as saving nothing
    ("a contribution on the day of a sale", 1300, 500,
     (1300, 500),
     _each(_MONTHS, ("ira", 0, -500, "CONTRIBUTION"),
           ("ira", 0, -800, "YOU SOLD FUND", "Sell"),
           ("ira", 0, 1300, "YOU BOUGHT FUND", "Buy"))),
    ("rollover not linked, DEPOSIT", 20000, 0,
     20000,
     [("ira", 60, -240000, "DEPOSIT")]),
    ("rollover not linked, TRANSFER", 20000, 0,
     20000,
     [("ira", 60, -240000, "TRANSFER FROM CUSTODIAN")]),
    ("linked rollover less a fee", 3327.08, 0,
     3327.08,
     [("old", 65, 40000, "WITHDRAWAL"), ("ira", 60, -39925, "DEPOSIT")]),
    ("401k to IRA, a week on the way", 333.33, 0,
     333.33,
     [("old", 67, 4000, "WITHDRAWAL"), ("ira", 60, -4000, "DEPOSIT")]),
    ("cash swept out of an IRA and back", 250, 0, 250,
     [("ira", 60, 3000, "CASH SWEEP"), ("ira", 57, -3000, "CASH SWEEP")]),
    ("an excess contribution sold", 75, 0,
     75,
     [("ira", 60, -900, "EXCESS CONTRIBUTION SELL", "Sell")]),
    ("after-tax 401k moved to Roth in a week", 6000, 3000,
     6000,
     _each(_MONTHS, ("old", 10, -3000, "AFTER-TAX CONTRIBUTION"),
           ("old", 7, 3000, "WITHDRAWAL"), ("rira", 0, -3000, "DEPOSIT"))),
    ("dividends reinvested", 133.33, 0,
     (133.33, 0),
     _each((30, 120, 210, 300),
           ("ira", 0, -400, "DIVIDEND RECEIVED", "Dividend"),
           ("ira", 0, 400, "REINVESTMENT", "Buy"))),
    ("a large rollover in two parts", 3333.33, 0,
     3333.33,
     [("old", 65, 40000, "WITHDRAWAL"), ("ira", 60, -25000, "DEPOSIT"),
      ("ira", 59, -15000, "DEPOSIT")]),
    ("rollover into an account typed retirement", 20000, 0,
     20000,
     [("ret", 60, -240000, "DEPOSIT")]),
    ("401k with a loan repaid each payday", 975, 650, 975,
     _each(_FORTNIGHTS, ("old", 0, -300, "EMPLOYEE CONTRIBUTION"),
           ("old", 0, -150, "LOAN REPAYMENT"))),
    ("dividends under an abbreviation", 133.33, 0, 133.33,
     _each((30, 121, 212, 303), ("ira", 0, -400, "QUAL DIV INDEX FUND"))),
    ("a small rollover in two parts", 750, 0, 750,
     [("old", 65, 9000, "WITHDRAWAL"), ("ira", 60, -5000, "DEPOSIT"),
      ("ira", 59, -4000, "DEPOSIT")]),
    ("401k to a new 401k, six weeks on the way", 3333.33, 0, 3333.33,
     [("old", 102, 40000, "WITHDRAWAL"), ("new", 60, -40000, "DEPOSIT")]),
    ("a 401k's rollover not linked, TRANSFER IN", 5000, 0, 5000,
     [("new", 60, -60000, "TRANSFER IN")]),
    ("monthly journal from an IRA not linked", 600, 0, 600,
     _each(_MONTHS, ("rira", 0, -600, "JOURNAL FROM XXXX1234"))),
    ("a small rollover not linked, DEPOSIT", 416.67, 0, 416.67,
     [("ira", 60, -5000, "DEPOSIT")]),
    ("401k to IRA, twelve days on the way", 500, 0, 500,
     [("old", 72, 6000, "DISTRIBUTION CHECK"), ("ira", 60, -6000, "DEPOSIT")]),
    ("the same, a large one called CONTRIBUTION", 6666.67, 0, 6666.67,
     [("old", 72, 80000, "WITHDRAWAL"), ("ira", 60, -80000, "CONTRIBUTION")]),
]


class AYearOfEachHousehold(_Household):
    """No ordinary saver reads below the truth. What reads above it is money
    that nothing in its rows tells from saving, listed last in the table."""

    def setUp(self):
        super().setUp()
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('hsa','it1','Health Savings',"
            "'depository','hsa',4000), ('ret','it1','Retirement account',"
            "'investment','retirement',5000), ('new','it1','New Workplace',"
            "'investment','401k',5000)")

    def _read(self, feed, rows):
        """The monthly saving of a year with `rows`, stored as `feed`
        stores them."""
        from oikonome.engine.compat import jsonb
        from oikonome.sync import mx
        self.conn.execute("DELETE FROM transactions")
        add_txn(self.conn, TODAY - dt.timedelta(days=500), 5.0, "Fee",
                account="ira", primary="BANK_FEES")
        for i, (acct, ago, amt, line, *cat) in enumerate(rows):
            cat = cat[0] if cat else "Transfer"
            way = "IN" if amt < 0 else "OUT"
            primary, raw = f"TRANSFER_{way}", {}
            detailed = f"TRANSFER_{way}_" + (
                "ACCOUNT_TRANSFER" if cat == "Transfer"
                else "INVESTMENT_AND_RETIREMENT_FUNDS")
            if feed == "mx":
                top = "Transfer" if cat == "Transfer" else "Investments"
                primary, detailed = mx._category(cat, top, amt, line)
                raw = {"category": cat, "top_level_category": top}
            add_txn(self.conn, TODAY - dt.timedelta(days=ago), amt, line,
                    account=acct, primary=primary, detailed=detailed,
                    txn_id=f"{feed}:h{i}")
            self.conn.execute(
                "UPDATE transactions SET raw = %s WHERE id = %s",
                (jsonb(raw), f"{feed}:h{i}"))
        got = self.saving()
        return got["monthly"] if got else 0

    def test_the_monthly_saving_of_each(self):
        for name, floor, truth, ours, rows in HOUSEHOLDS:
            want = truth if ours is None else ours
            if not isinstance(want, tuple):
                want = (want, want)
            for feed, figure in zip(("plaid", "mx"), want):
                with self.subTest(household=name, feed=feed):
                    got = self._read(feed, rows)
                    self.assertAlmostEqual(got, figure, 2)
                    self.assertGreaterEqual(round(got, 2),
                                            min(floor, truth))

    def test_nothing_but_the_two_kinds_of_move_is_ever_taken_out(self):
        # For any household
        # the figure is every deposit less those (a) named as a move and
        # (b) with an equal outflow, no buy or fee, from another retirement
        # account within three days, one deposit for each such outflow.
        import random
        rnd = random.Random(20261124)
        nest = ("ira", "rira", "old", "new", "hsa")
        named = ("ROLLOVER", "ROTH CONVERSION", "ACAT IN",
                 "TRANSFER OF ASSETS", "TRUSTEE TO TRUSTEE",
                 "RECHARACTERIZATION")
        plain = ("DEPOSIT", "CONTRIBUTION", "ACH IN", "JOURNAL", "PAYROLL",
                 "FUND PURCHASE BY ACH", "TRANSFER", "SWEEP",
                 "RECHARACTERIZED CONTRIBUTION")
        left = ("WITHDRAWAL", "TRANSFER OUT", "DISTRIBUTION", "SWEEP")
        stayed = (("PURCHASE", "Buy"), ("INDEX FUND", _FUND),
                  ("CUSTODIAL FEE", "Transfer"))
        for n in range(60):
            rows = []
            for _ in range(rnd.randint(2, 14)):
                acct = rnd.choice((*nest, "chk"))
                day, amt = rnd.randint(10, 40), rnd.choice((300, 700))
                if rnd.random() < 0.55:
                    rows.append((acct, day, -amt, rnd.choice(
                        named if rnd.random() < 0.2 else plain)))
                elif rnd.random() < 0.6:
                    rows.append((acct, day, amt, rnd.choice(left)))
                else:
                    rows.append((acct, day, amt, *rnd.choice(stayed)))
            deposits = [r for r in rows if r[2] < 0 and r[0] in nest
                        and r[3] not in named]
            least = most = -sum(r[2] for r in deposits)
            for amt in (300, 700):
                out = [r for r in rows if r[2] == amt and r[0] in nest
                       and r[3] in left]
                moved = [d for d in deposits if d[2] == -amt and any(
                    o[0] != d[0] and abs(o[1] - d[1]) <= 3 for o in out)]
                least -= amt * min(len(out), len(moved))
            for feed in ("plaid", "mx"):
                with self.subTest(household=n, feed=feed, rows=rows):
                    got = self._read(feed, rows) * 12
                    self.assertGreaterEqual(got, least - 0.1)
                    self.assertLessEqual(got, most + 0.1)


class SavingAveragesOverTheDaysCovered(_Household):
    def test_a_young_plan_ledger_is_read_at_its_rate(self):
        # semi-monthly $400 since late June: 10 deposits over ~5 months
        days = [dt.date(2026, 6, 30), dt.date(2026, 7, 15),
                dt.date(2026, 7, 31), dt.date(2026, 8, 15),
                dt.date(2026, 8, 31), dt.date(2026, 9, 15),
                dt.date(2026, 9, 30), dt.date(2026, 10, 15),
                dt.date(2026, 10, 31), dt.date(2026, 11, 15)]
        add_txn(self.conn, dt.date(2026, 6, 26), 5.0, "Plan fee",
                account="old", primary="TRANSFER_OUT",
                detailed="PLAN_FEE")
        for d in days:
            add_txn(self.conn, d, -400.0, "Plan: Contribution",
                    account="old", primary="TRANSFER_IN",
                    detailed="PLAN_CONTRIBUTION")
        got = self.saving()
        # 152 days is ~5 months, so ~$800/mo (calendar months said 6)
        self.assertEqual(got["months"], 5.0)
        self.assertAlmostEqual(got["monthly"], 4000 * 365 / 152 / 12, 2)


    def test_months_is_one_type_at_the_floor(self):
        add_txn(self.conn, TODAY - dt.timedelta(days=39), 1.0, "Plan fee",
                account="old", primary="TRANSFER_OUT", detailed="PLAN_FEE")
        add_txn(self.conn, TODAY - dt.timedelta(days=20), -900.0,
                "Plan: Contribution", account="old", primary="TRANSFER_IN",
                detailed="PLAN_CONTRIBUTION")
        got = self.saving()
        self.assertEqual(got["months"], 3.0)
        self.assertIsInstance(got["months"], float)


class ARestoredEstimateNearTheCeiling(_Household):
    def test_the_page_still_answers(self):
        for sched in ({"67": 1e308}, {"62": 1.5e308}, {"67": 2e12}):
            with self.subTest(sched=sched):
                write_config(self.conn, birthdate="1980-03-01",
                             ret_wizard_answers=None, ss_estimates=sched)
                r = self.client.get(
                    "/api/retirement?age=60&end=75&spend=40000&ssage=70")
                self.assertEqual(r.status_code, 200, r.text[:200])
                self.assertEqual(r.json()["inputs"]["your_ss"], 0)


class APersonsNameIsNotAnIra(unittest.TestCase):
    """A bank account is retirement money for the word IRA as a product
    writes it — in capitals too — never for a person called Ira."""

    NAMES = (
        ("Ira's Checking", "savings", "cash"),
        ("IRA'S CHECKING", "savings", "cash"),
        ("Ira Sample Savings", "savings", "cash"),
        ("IRA SAMPLE SAVINGS", "savings", "cash"),
        ("JOINT CHECKING - IRA", "savings", "cash"),
        ("Ira Share Draft", "savings", "cash"),
        ("Ira Primary Share", "savings", "cash"),
        ("IRA Share", "savings", "td"),
        ("IRA SAVINGS", "savings", "td"),
        ("IRA MONEY MARKET", "money market", "td"),
        ("IRA Money Market", "money market", "td"),
        ("IRA", "cd", "td"),
        ("Traditional IRA Share", "savings", "td"),
        ("SEP IRA", "savings", "td"),
        ("Share Certificate IRA", "cd", "td"),
        ("Ira CD", "cd", "td"),
        ("Roth Ira Cd", "cd", "roth"),
        ("roth ira certificate", "cd", "roth"),
        ("ROTH IRA SAVINGS", "savings", "roth"),
        ("SEP IRA CHECKING", "checking", "cash"),
        ("Traditional Savings", "savings", "cash"),
        ("Miranda's savings", "savings", "cash"),
        ("COVERDELL", "savings", "cash"),
    )

    def test_names(self):
        from oikonome.engine.retirement import bucket_of
        for name, sub, want in self.NAMES:
            with self.subTest(name=name):
                self.assertEqual(bucket_of("depository", sub, name), want)

    def test_a_checking_account_is_never_an_ira(self):
        from oikonome.engine.retirement import bucket_of
        for name in ("Roth IRA Checking", "IRA Share Draft", "Ira Share"):
            with self.subTest(name=name):
                self.assertEqual(
                    bucket_of("depository", "checking", name), "cash")


if __name__ == "__main__":
    unittest.main()
