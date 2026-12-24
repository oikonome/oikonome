"""Business books — bucket classification, §195/§248 start-up
deduction calc, and the P&L."""
import datetime as dt
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import books, entities

from .util import (_admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts,
                   TODAY)


class StartupDeductionTests(unittest.TestCase):
    def test_under_5k_fully_immediate(self):
        d = books.startup_deduction(3000)
        self.assertEqual(d["immediate"], 3000.0)
        self.assertEqual(d["amortizable"], 0.0)

    def test_between_caps_amortizes_remainder(self):
        d = books.startup_deduction(20000)
        self.assertEqual(d["immediate"], 5000.0)
        self.assertEqual(d["amortizable"], 15000.0)
        self.assertEqual(d["monthly_amortization"], round(15000 / 180, 2))

    def test_amortization_adds_up_to_the_amortizable_amount(self):
        # The yearly shares over the 180 months must sum to exactly the
        # amount amortized: a monthly figure rounded first and multiplied
        # deducts more (or less) than the business spent. Starts mid-year,
        # so the schedule runs into a sixteenth calendar year.
        begins = dt.date(2021, 7, 1)
        for total in (6000, 9000, 7777.77):
            d = books.startup_deduction(total)
            shares = [books.deduction_for_year(d, y, begins)
                      ["amortization_this_year"] for y in range(2021, 2038)]
            self.assertEqual(round(sum(shares), 2), d["amortizable"], total)
            # no year strays more than a cent from its exact share
            exact = d["amortizable"] / 180 * 12
            for share in shares[1:15]:
                self.assertLessEqual(abs(share - exact), 0.01, total)

    def test_phaseout_above_50k(self):
        # $53,000 total → immediate = 5000 - (53000-50000) = 2000
        d = books.startup_deduction(53000)
        self.assertEqual(d["immediate"], 2000.0)
        self.assertEqual(d["amortizable"], 51000.0)

    def test_phaseout_fully_eliminates_at_55k(self):
        d = books.startup_deduction(60000)
        self.assertEqual(d["immediate"], 0.0)
        self.assertEqual(d["amortizable"], 60000.0)

    def test_boundary_exactly_50k_keeps_full_immediate(self):
        # phaseout begins only once costs EXCEED $50k — at exactly $50k the
        # full $5,000 immediate deduction survives (guards a > vs >= off-by-one)
        d = books.startup_deduction(50000)
        self.assertEqual(d["immediate"], 5000.0)
        self.assertEqual(d["amortizable"], 45000.0)

    def test_boundary_exactly_55k_zeroes_immediate(self):
        # $5k reduced dollar-for-dollar by the $5k excess → exactly 0, floored
        d = books.startup_deduction(55000)
        self.assertEqual(d["immediate"], 0.0)
        self.assertEqual(d["amortizable"], 55000.0)


class DefaultBucketTests(unittest.TestCase):
    def test_before_start_is_startup(self):
        start = dt.date(2026, 7, 1)
        self.assertEqual(books.default_bucket(start, dt.date(2026, 6, 1)),
                         "startup_195")

    def test_on_or_after_start_is_operating(self):
        start = dt.date(2026, 7, 1)
        self.assertEqual(books.default_bucket(start, dt.date(2026, 7, 15)),
                         "operating")

    def test_no_start_date_defaults_operating(self):
        self.assertEqual(books.default_bucket(None, dt.date(2026, 6, 1)),
                         "operating")


class PnlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"bk-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.ent = entities.create_entity(
            self.conn, name="Acme LLC", structure="sole_prop",
            business_start_date="2026-06-25")
        # a business account: all its transactions are business
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,balance_current)"
            " VALUES ('biz','it1','Biz Checking','depository','checking',1000)")
        entities.assign_account(self.conn, "biz", self.ent["id"])

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def test_classify_and_pnl(self):
        # revenue (money in = negative), operating expense, an org cost pre-open
        add_txn(self.conn, TODAY, -500.0, "CLIENT PAYMENT", account="biz",
                primary="INCOME", txn_id="rev1")
        add_txn(self.conn, TODAY, 80.0, "OFFICE DEPOT", account="biz",
                txn_id="op1")
        add_txn(self.conn, dt.date(2026, 6, 5), 120.00, "SECRETARY OF STATE",
                account="biz", txn_id="org1")
        books.classify(self.conn, "op1", "operating", sched_c_line="Supplies")
        books.classify(self.conn, "org1", "organizational")

        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 500.0)
        self.assertEqual(p["operating_expenses"], 80.0)
        self.assertEqual(p["net_operating"], 420.0)
        self.assertEqual(p["organizational"], 120.00)
        self.assertEqual(p["operating_by_line"].get("Supplies"), 80.0)
        # org cost feeds the §248 deduction calc
        self.assertEqual(p["organizational_deduction"]["immediate"], 120.00)

    def test_a_year_pnl_reads_the_entity_history_once(self):
        """The year's §195/§248 scan and the capital account's cumulative
        net income both need the entity's whole history. Each reading its
        own copy made one Business page load scan it several times; the
        figures must come from one shared read, and the tax estimate (which
        has no use for the capital block) must not pay for another."""
        from unittest import mock
        from oikonome.engine import selfemploy
        add_txn(self.conn, TODAY, -500.0, "CLIENT PAYMENT", account="biz",
                primary="INCOME", txn_id="rev1")
        add_txn(self.conn, dt.date(2026, 6, 5), 120.00, "SECRETARY OF STATE",
                account="biz", txn_id="org1")
        books.classify(self.conn, "org1", "organizational")
        real = books.entity_transactions
        calls = []

        def counting(conn, eid, year=None):
            calls.append(year)
            return real(conn, eid, year)

        with mock.patch.object(books, "entity_transactions", counting):
            p = books.pnl(self.conn, self.ent["id"], TODAY.year)
            self.assertEqual(calls.count(None), 1, calls)
            # 500 revenue less the 120 organizational cost, deducted in
            # full the year the business begins
            self.assertEqual(p["capital"]["net_income"], 380.0)
            self.assertEqual(p["organizational_deduction"]["total"], 120.0)
            calls.clear()
            books.pnl(self.conn, self.ent["id"])
            self.assertEqual(calls, [None])
            calls.clear()
            # one history read, the year's rows filtered from it
            selfemploy.estimated_tax(self.conn, self.ent["id"], TODAY.year)
            self.assertEqual(calls, [None])

    def test_bucket_only_reclassify_keeps_the_confirmed_schedule_c_line(self):
        """`sched_c_line` is an OPTIONAL argument, so the Books tab's
        bucket dropdown sends bucket alone — and EXCLUDED wrote that None over
        a line the user had already confirmed, quietly demoting the row to
        Unclassified on the P&L and in the year-end accountant package."""
        add_txn(self.conn, TODAY, 80.0, "OFFICE DEPOT", account="biz",
                txn_id="keep1")
        books.classify(self.conn, "keep1", "operating", sched_c_line="Supplies",
                       note="box of pens")
        books.classify(self.conn, "keep1", "startup_195")   # bucket only
        row = self.conn.execute(
            "SELECT bucket, sched_c_line, note FROM business_txn_class "
            "WHERE txn_id='keep1'").fetchone()
        self.assertEqual(row["bucket"], "startup_195")      # the ask applied
        self.assertEqual(row["sched_c_line"], "Supplies")   # the rest survived
        self.assertEqual(row["note"], "box of pens")

    def test_entity_transactions_show_a_restored_amountless_row_as_zero(self):
        # an archive row that had no amount is restored at 0 with a marker
        # (the column refuses NULL since migration 205); the worksheet
        # renders it as 0.0 rather than failing on the row
        add_txn(self.conn, TODAY, 0.0, "AMOUNTLESS", account="biz",
                txn_id="nullamt")
        self.conn.execute(
            "UPDATE transactions SET raw = COALESCE(raw, '{}'::jsonb) || "
            "'{\"_amount_missing\": true}'::jsonb WHERE id = 'nullamt'")
        rows = books.entity_transactions(self.conn, self.ent["id"])
        row = next(r for r in rows if r["id"] == "nullamt")
        self.assertEqual(row["amount"], 0.0)

    def test_reclassified_capital_injection_is_not_revenue(self):
        # The owner's capital transfer into the business account came from
        # the aggregator as TRANSFER_IN; a merchant-wide rule later rewrote
        # its category. Capital is still not revenue — unless the user
        # says INCOME outright.
        add_txn(self.conn, TODAY, -300.0, "CLIENT", account="biz",
                primary="INCOME", txn_id="rev3")
        add_txn(self.conn, TODAY, -5000.0, "VENMO OWNER", account="biz",
                primary="GENERAL_SERVICES", txn_id="cap1")
        self.conn.execute("UPDATE transactions SET category_plaid='TRANSFER_IN', "
                          "category_source='rule_user' WHERE id='cap1'")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 300.0)
        self.conn.execute("UPDATE transactions SET category_override='INCOME' "
                          "WHERE id='cap1'")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 5300.0)

    def test_cc_payment_excluded_from_pnl(self):
        # a credit-card payment (detailed category) must NOT count as revenue
        # or operating expense — it's a double-count, not a business cost
        add_txn(self.conn, TODAY, -300.0, "CLIENT", account="biz",
                primary="INCOME", txn_id="rev2")
        add_txn(self.conn, TODAY, 500.0, "CHASE CARD PMT", account="biz",
                primary="LOAN_PAYMENTS",
                detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", txn_id="ccp")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 300.0)
        self.assertEqual(p["operating_expenses"], 0.0)   # CC pmt excluded
        self.assertEqual(p["net_operating"], 300.0)

    def _partial_link(self, expense_id, deposit_id, amount):
        self.conn.execute(
            "INSERT INTO reimbursements (expense_id, reimburse_id, partial, "
            "amount) VALUES (%s,%s,1,%s)", (expense_id, deposit_id, amount))

    def test_partial_reimbursement_nets_both_sides_of_the_books(self):
        """A deposit that carried one business charge back with it is
        revenue only in the part no charge claimed, and the charge is an
        expense only in the part not repaid. Gross on both sides leaves net
        right but overstates Schedule C receipts AND expenses by the repaid
        amount."""
        add_txn(self.conn, TODAY, -3000.0, "CLIENT PAYMENT", account="biz",
                primary="INCOME", txn_id="dep1")
        add_txn(self.conn, TODAY, 200.0, "OFFICE DEPOT", account="biz",
                txn_id="exp1")
        books.classify(self.conn, "exp1", "operating", sched_c_line="Supplies")
        self._partial_link("exp1", "dep1", 200.0)
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 2800.0)
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertEqual(p["net_operating"], 2800.0)
        self.assertNotIn("Supplies", p["operating_by_line"])

    def test_old_style_transfer_stamp_keeps_the_unclaimed_revenue(self):
        """A client payment an older partial link stamped TRANSFER_IN, whose
        links claim only $200 of its $3,000, is still $2,800 of revenue —
        the same figure personal income reads for it."""
        add_txn(self.conn, TODAY, -3000.0, "CLIENT PAYMENT", account="biz",
                primary="INCOME", txn_id="dep2")
        add_txn(self.conn, TODAY, 200.0, "OFFICE DEPOT", account="biz",
                txn_id="exp2")
        books.classify(self.conn, "exp2", "operating", sched_c_line="Supplies")
        self._partial_link("exp2", "dep2", 200.0)
        self.conn.execute("UPDATE transactions SET category_override="
                          "'TRANSFER_IN' WHERE id='dep2'")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 2800.0)
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertEqual(p["net_operating"], 2800.0)

    def test_deposit_used_up_by_partial_links_does_not_understate_net(self):
        """Once partial links claim the whole deposit it becomes a transfer
        and leaves revenue; the charge it repaid must leave expenses too,
        or net profit drops by money that came back."""
        add_txn(self.conn, TODAY, -500.0, "CLIENT", account="biz",
                primary="INCOME", txn_id="rev9")
        add_txn(self.conn, TODAY, 300.0, "HARDWARE", account="biz",
                txn_id="exp9")
        add_txn(self.conn, TODAY, -120.0, "VENDOR REFUND", account="biz",
                primary="TRANSFER_IN", txn_id="dep9")
        books.classify(self.conn, "exp9", "operating", sched_c_line="Supplies")
        self._partial_link("exp9", "dep9", 120.0)
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 500.0)
        self.assertEqual(p["operating_expenses"], 180.0)
        self.assertEqual(p["operating_by_line"].get("Supplies"), 180.0)
        self.assertEqual(p["net_operating"], 320.0)

    def test_partially_reimbursed_startup_cost_counts_net(self):
        """The §195 total (this year's and the lifetime one the deduction is
        judged on) counts only the part of a pre-opening cost not repaid."""
        add_txn(self.conn, dt.date(2026, 6, 10), 1000.0, "LAWYER",
                account="biz", txn_id="su9")
        add_txn(self.conn, dt.date(2026, 6, 20), -400.0, "PARTNER SHARE",
                account="biz", primary="TRANSFER_IN", txn_id="dep8")
        self._partial_link("su9", "dep8", 400.0)
        p = books.pnl(self.conn, self.ent["id"], 2026)
        self.assertEqual(p["startup_195"], 600.0)
        self.assertEqual(p["startup_deduction"]["total"], 600.0)
        row = next(r for r in books.entity_transactions(self.conn,
                                                        self.ent["id"])
                   if r["id"] == "su9")
        self.assertEqual(row["amount"], 1000.0)    # the ledger stays gross
        self.assertEqual(row["net_amount"], 600.0)

    def test_vendor_refund_nets_the_expense_not_gross_receipts(self):
        """Money a merchant gives back reverses the expense it refunds. Read
        as revenue it overstates gross receipts and leaves the expense line
        at its pre-refund figure."""
        add_txn(self.conn, TODAY, -2000.0, "CLIENT PAYMENT", account="biz",
                primary="INCOME", txn_id="rf-rev")
        add_txn(self.conn, TODAY, 500.0, "CHAIR SHOP", account="biz",
                txn_id="rf-buy")
        add_txn(self.conn, TODAY, -500.0, "CHAIR SHOP", account="biz",
                txn_id="rf-back")
        books.classify(self.conn, "rf-buy", "operating",
                       sched_c_line="Supplies")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 2000.0)
        self.assertEqual(p["operating_expenses"], 0.0)
        self.assertNotIn("Supplies", p["operating_by_line"])
        self.assertEqual(p["net_operating"], 2000.0)

    def test_refund_of_a_startup_cost_nets_the_startup_total(self):
        """A pre-opening cost that came back reduces the §195 total — this
        year's and the lifetime one the allowance is judged on."""
        add_txn(self.conn, dt.date(2026, 6, 5), 900.0, "TRADE SHOW",
                account="biz", primary="TRAVEL", txn_id="rf-su")
        add_txn(self.conn, dt.date(2026, 6, 9), -300.0, "TRADE SHOW",
                account="biz", primary="TRAVEL", txn_id="rf-su-back")
        p = books.pnl(self.conn, self.ent["id"], 2026)
        self.assertEqual(p["revenue"], 0.0)
        self.assertEqual(p["startup_195"], 600.0)
        self.assertEqual(p["startup_deduction"]["total"], 600.0)

    def test_capital_injection_before_opening_leaves_startup_total_whole(self):
        """Money in whose original category was a transfer is capital, not a
        refund, in EVERY total — the year-scoped figure is read from the
        lifetime scan, so a scan that netted it off the pre-opening costs
        shrank the year's start-up deduction by the owner's own injection
        while the lifetime view still showed the full cost."""
        add_txn(self.conn, dt.date(2026, 6, 5), 4000.0, "FIT-OUT CO",
                account="biz", primary="GENERAL_SERVICES", txn_id="cap-cost")
        add_txn(self.conn, dt.date(2026, 6, 10), -3000.0, "PAYAPP OWNER",
                account="biz", primary="GENERAL_SERVICES", txn_id="cap-in")
        self.conn.execute("UPDATE transactions SET category_plaid='TRANSFER_IN', "
                          "category_source='rule_user' WHERE id='cap-in'")
        yearly = books.pnl(self.conn, self.ent["id"], 2026)
        lifetime = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(lifetime["startup_deduction"]["total"], 4000.0)
        self.assertEqual(yearly["startup_deduction"]["total"], 4000.0)
        self.assertEqual(yearly["startup_195"], 4000.0)
        self.assertEqual(yearly["revenue"], 0.0)

    def test_uncategorized_inflow_is_still_revenue(self):
        """Only a spending category marks an inflow as a refund; a payment
        with a blank or user-invented category stays gross receipts."""
        add_txn(self.conn, TODAY, -700.0, "CLIENT", account="biz",
                primary=None, txn_id="rf-blank")
        add_txn(self.conn, TODAY, -300.0, "CLIENT", account="biz",
                primary="Consulting fees", txn_id="rf-custom")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["revenue"], 1000.0)

    def test_unclassified_pre_start_defaults_to_startup(self):
        # a pre-open cost with NO explicit class defaults to §195 start-up
        add_txn(self.conn, dt.date(2026, 6, 10), 12.00, "DOMAIN REGISTRAR",
                account="biz", txn_id="su1")
        p = books.pnl(self.conn, self.ent["id"])
        self.assertEqual(p["startup_195"], 12.00)
        self.assertEqual(p["operating_expenses"], 0.0)


if __name__ == "__main__":
    unittest.main()


class SchedCSuggestTests(unittest.TestCase):
    """Suggest-and-confirm for Schedule C lines.

    The personal side AUTO-APPLIES a learned merchant category because a
    wrong one is cosmetic. A wrong Schedule C line is a wrong number on a
    filed tax return, so the business side proposes and a human confirms —
    deliberately the opposite behaviour, and the reason this returns
    suggestions instead of writing them.
    """

    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"sc-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('bizchk','it1','Biz','depository',"
            "'checking',1000)")
        self.ent = entities.create_entity(self.conn, name="Acme LLC",
                                          structure="sole_prop")
        entities.assign_account(self.conn, "bizchk", self.ent["id"])
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _suggest(self):
        return {s["txn_id"]: s
                for s in books.suggest_lines(self.conn, self.ent["id"])}

    def test_learns_from_this_entitys_own_prior_decision(self):
        a = add_txn(self.conn, TODAY, 40.0, "AWS", account="bizchk")
        b = add_txn(self.conn, TODAY, 55.0, "AWS", account="bizchk")
        books.classify(self.conn, a, "operating", sched_c_line="Utilities")
        self.conn.commit()
        s = self._suggest()
        self.assertNotIn(a, s, "an already-classified row is not suggested")
        self.assertEqual("Utilities", s[b]["suggested_line"])
        self.assertEqual("merchant", s[b]["source"],
                         "a prior decision by this entity is the strong source")

    def test_the_bank_category_is_never_a_suggestion(self):
        """The bank's category says what a row looks like to a consumer;
        a business's line comes from the vendor's kind or the owner."""
        t = add_txn(self.conn, TODAY, 30.0, "SOME CAFE", account="bizchk",
                    primary="FOOD_AND_DRINK")
        self.conn.commit()
        s = self._suggest()
        self.assertIsNone(s[t]["suggested_line"])
        self.assertIsNone(s[t]["source"])

    def test_unknown_merchant_and_category_suggests_nothing(self):
        """Silence beats a confident wrong line on a tax form."""
        t = add_txn(self.conn, TODAY, 20.0, "MYSTERY VENDOR",
                    account="bizchk", primary="")
        self.conn.commit()
        s = self._suggest()
        self.assertIsNone(s[t]["suggested_line"])
        self.assertIsNone(s[t]["source"])

    def test_suggesting_writes_nothing(self):
        """The whole point: nothing is classified until a human confirms."""
        add_txn(self.conn, TODAY, 30.0, "SOME CAFE", account="bizchk",
                primary="FOOD_AND_DRINK")
        self.conn.commit()
        self._suggest()
        n = self.conn.execute(
            "SELECT count(*) AS n FROM business_txn_class").fetchone()["n"]
        self.assertEqual(0, n, "suggest_lines wrote a classification")

    def test_suggestion_carries_a_bucket_so_confirm_is_one_action(self):
        """classify() requires a bucket, and the bucket is not a guess — it
        falls out of the entity's start date. Returning it means a confirm
        is one click instead of asking the user to restate a date-derived
        fact."""
        t = add_txn(self.conn, TODAY, 30.0, "SOME CAFE", account="bizchk",
                    primary="FOOD_AND_DRINK")
        self.conn.commit()
        s = self._suggest()[t]
        self.assertIn(s["suggested_bucket"], books.BUCKETS)

    def test_invented_line_is_refused(self):
        """Schedule C Part II is a printed list — an invented line cannot be
        reported, so it must not be storable."""
        t = add_txn(self.conn, TODAY, 10.0, "X", account="bizchk")
        self.conn.commit()
        with self.assertRaises(ValueError):
            books.classify(self.conn, t, "operating",
                           sched_c_line="creative_accounting")


class YearEndPackageTests(unittest.TestCase):
    """One file with everything a CPA asks for.

    One download carries the P&L, balance sheet, 1099s, mileage log and
    the categorized ledger. Each part also has its own endpoint; the
    failure mode this guards is not a missing report, it is a person
    exporting four things and forgetting the fifth.
    """

    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web import security
        from oikonome.web.app import app
        # one signup per test: keep the per-IP limiter out of the way
        security._limiter._hits.clear()
        self.client = TestClient(app)
        r = self.client.post("/api/signup", data={
            "email": f"pkg-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        self.tid = self.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(self.tid)
        try:
            seed_accounts(conn)
            self.ent = entities.create_entity(
                conn, name="Acme LLC", structure="sole_prop")
            conn.commit()
        finally:
            conn.close()

    def test_package_contains_every_report(self):
        import io
        import zipfile
        r = self.client.get(
            f"/api/business/entities/{self.ent['id']}/package.zip")
        self.assertEqual(200, r.status_code, r.text)
        self.assertEqual("application/zip", r.headers["content-type"])
        names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
        for f in ("README.txt", "profit-and-loss.csv", "ledger.csv",
                  "balance-sheet.csv", "vendors-1099.csv", "mileage.csv"):
            self.assertIn(f, names, f"package is missing {f}")

    def test_vendor_csv_total_is_the_whole_amount_paid(self):
        """'Total paid' is everything the business paid the vendor; the card
        part and the 1099-NEC amount are separate columns, so no column
        headed as the whole holds only a part of it."""
        import csv
        import io
        import zipfile
        conn = tenancy.tenant_connect(self.tid)
        try:
            conn.execute(
                "INSERT INTO accounts (id,item_id,name,type,subtype,"
                "balance_current) VALUES ('vbiz','it1','Biz Checking',"
                "'depository','checking',0), ('vcard','it1','Biz Card',"
                "'credit','credit card',0)")
            for acct in ("vbiz", "vcard"):
                entities.assign_account(conn, acct, self.ent["id"])
            today = dt.date.today()
            add_txn(conn, today, 1000.0, "PAID CONTRACTOR", account="vbiz",
                    txn_id="vc1")
            add_txn(conn, today, 500.0, "PAID CONTRACTOR", account="vcard",
                    txn_id="vc2")
            conn.commit()
        finally:
            conn.close()
        r = self.client.get(
            f"/api/business/entities/{self.ent['id']}/package.zip")
        rows = list(csv.reader(io.StringIO(zipfile.ZipFile(
            io.BytesIO(r.content)).read("vendors-1099.csv").decode())))
        self.assertEqual(rows[0], ["Vendor", "Total paid",
                                   "Paid by card (not 1099-NEC)",
                                   "1099-NEC amount", "Marked reportable"])
        row = next(x for x in rows[1:] if x[0] == "PAID CONTRACTOR")
        self.assertEqual(row[1:4], ["1500.00", "500.00", "1000.00"])

    def test_readme_says_what_this_is_not(self):
        """Bookkeeping output, not a filed return — and rows with no line
        are called out, because they need a decision before filing."""
        import io
        import zipfile
        r = self.client.get(
            f"/api/business/entities/{self.ent['id']}/package.zip")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        readme = z.read("README.txt").decode()
        self.assertIn("NOT tax advice", readme)
        self.assertIn("needs a line", readme)

    def test_download_filename_survives_a_non_latin_entity_name(self):
        """`_filename_safe` must not keep every Unicode-aware
        str.isalnum() letter; otherwise Greek/Cyrillic/CJK letters pass
        straight through and raise the latin-1 UnicodeEncodeError the function
        exists to prevent. A business named in a non-Latin script is entirely
        ordinary."""
        from oikonome.web.api import _filename_safe
        for name in ("\u03a9 Consulting", "\u65e5\u672c\u306e\u4f1a\u793e",
                     "\u042f\u043d\u0434\u0435\u043a\u0441", "Caf\u00e9 Ltd"):
            out = _filename_safe(name, "entity")
            # must be encodable as a header value, and never empty
            f'attachment; filename="{out}"'.encode("latin-1")
            self.assertTrue(out)

    def test_ledger_rows_re_foot_to_the_pnl(self):
        """The P&L counts a partly repaid charge net of what came back, so
        both ledgers carry that net beside the bank's gross: summed, the
        rows must equal the operating-expense line they sit under."""
        import csv
        import io
        import zipfile
        from oikonome.web import data as d
        conn = tenancy.tenant_connect(self.tid)
        try:
            ch = add_txn(conn, TODAY, 300.0, "INVENTED SUPPLY HOUSE")
            dep = add_txn(conn, TODAY, -100.0, "INVENTED PARTNER REPAYS",
                          account="chk", primary="INCOME")
            for t in (ch, dep):
                conn.execute("UPDATE transactions SET entity_id=%s "
                             "WHERE id=%s", (self.ent["id"], t))
            books.classify(conn, ch, "operating",
                           sched_c_line="Office expense")
            d.link_reimbursement(conn, ch, dep, partial=True)
            conn.commit()
        finally:
            conn.close()
        base = f"/api/business/entities/{self.ent['id']}"
        pnl = self.client.get(f"{base}/pnl").json()
        want = round(float(pnl["operating_expenses"]), 2)
        self.assertEqual(want, 200.0)

        def _operating_net(rows):
            head = next(i for i, r in enumerate(rows) if r[:2] == ["Date", "Payee"])
            cols = rows[head]
            net, bucket = cols.index("Net amount"), cols.index("Bucket")
            return round(sum(float(r[net]) for r in rows[head + 1:]
                             if r and r[bucket] == "operating"), 2)

        r = self.client.get(f"{base}/pnl.csv")
        self.assertEqual(200, r.status_code, r.text)
        self.assertEqual(_operating_net(list(csv.reader(io.StringIO(r.text)))),
                         want)
        r = self.client.get(f"{base}/package.zip")
        led = zipfile.ZipFile(io.BytesIO(r.content)).read("ledger.csv").decode()
        self.assertEqual(_operating_net(list(csv.reader(io.StringIO(led)))),
                         want)

    def test_unknown_entity_404s(self):
        r = self.client.get(
            "/api/business/entities/00000000-0000-0000-0000-000000000000"
            "/package.zip")
        self.assertEqual(404, r.status_code)

    def test_pnl_line_keys_are_formula_safe(self):
        """An unclassified expense's free-text category_override never
        becomes a Schedule C line key in profit-and-loss.csv: it is summed
        under the one "needs a line" key, so the formula never reaches the
        file an accountant's Excel opens."""
        import io
        import zipfile
        payload = "=cmd|'/c calc.exe'!A1"
        conn = tenancy.tenant_connect(self.tid)
        try:
            conn.execute(
                """INSERT INTO transactions (id, account_id, date, amount,
                       name, category_override, entity_id, pending, removed)
                   VALUES ('pnl-inj','chk','2026-03-10',120.0,
                           'EVIL VENDOR', %s, %s, 0, 0)""",
                (payload, self.ent["id"]))
            conn.commit()
        finally:
            conn.close()
        r = self.client.get(
            f"/api/business/entities/{self.ent['id']}/package.zip")
        self.assertEqual(200, r.status_code, r.text)
        pnl = zipfile.ZipFile(io.BytesIO(r.content)).read(
            "profit-and-loss.csv").decode()
        self.assertNotIn("\n" + payload, pnl,
                         "a formula-leading line key reached the CSV raw")
        self.assertNotIn(payload, pnl)
        self.assertIn("Uncategorized — needs a line,120.00", pnl)
