"""A bill payment on the Month lens — among the biggest transactions and on
the paid-vs-planned card — prints under
the bill's name — the name the Bills page lists it by — not the bank's
descriptor the payment posted under.

A payment the ledger has no merchant name for falls back to its identity
key, which for a utility paid online is a statement string with a
reference number on it; the same month's Bills page calls it by the
bill's name. Every other row keeps the ledger's merchant name
(merchant_sql.shown_payee).
"""

import datetime as dt
import unittest

from oikonome.engine import merchant_dedup
from oikonome.web import lenses, report, todayview

from .util import add_bill, add_txn, make_db, write_config

TODAY = dt.date(2026, 7, 28)


class ABillPaymentPrintsUnderItsBillsName(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        add_bill(self.conn, "Lakeshore Power", 212.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 6, 14), by_month_day=14,
                 last_seen=dt.date(2026, 1, 1))
        add_txn(self.conn, dt.date(2026, 6, 14), 212.0,
                "LAKESHORE POWER EPAY 4417")
        add_txn(self.conn, dt.date(2026, 7, 14), 212.0,
                "LAKESHORE POWER EPAY 4417")
        # a charge that is no bill, under a merchant the person named
        add_txn(self.conn, dt.date(2026, 7, 9), 640.0, "PURCHASE TLWD 0091",
                merchant="Tlwd")
        merchant_dedup.rename(self.conn, "Tlwd", "Tallowood Outfitters")

    def tearDown(self):
        self.conn.close()

    def test_the_payment_reads_as_the_bill_and_the_rest_as_the_ledger(self):
        r = lenses.month_summary(self.conn, 2026, 7, today=TODAY)
        names = {t["amount"]: t["payee"] for t in r["biggest"]}
        self.assertEqual(names[212.0], "Lakeshore Power")
        self.assertEqual(names[640.0], "Tallowood Outfitters")

    def test_the_paid_vs_planned_rows_name_the_bill_too(self):
        """The card's paid rows are the same payments the Bills page lists:
        one bill, one name on every list of the month."""
        r = lenses.month_summary(self.conn, 2026, 7, today=TODAY)
        self.assertEqual([p["payee"] for p in r["bills"]["paid"]],
                         ["Lakeshore Power"])

    def test_todays_paid_rows_name_the_bill_too(self):
        """Today's cash timeline lists the month's paid bills: the same
        payment, the same name."""
        ctx = todayview.build_context(report.gather(self.conn, TODAY))
        labels = [r[2] for r in ctx["tl_past"]
                  if r[2] and r[2].endswith("paid ✓")]
        self.assertEqual(labels, ["Lakeshore Power — paid ✓"])


class AFeeThatRodeWithThePaymentIsTheBillsFee(unittest.TestCase):
    """A fee the bill names as its companion, matched to that payment,
    prints as the bill's fee beside the bill — and keeps the name it would
    print under on its own (merchant_sql.shown_payee), since the match is
    a guess: a coincidental charge must not lose its own name."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        add_bill(self.conn, "Lakeshore Power", 212.0, frequency="MONTHLY",
                 next_due=dt.date(2026, 6, 14), by_month_day=14,
                 last_seen=dt.date(2026, 1, 1))
        self.conn.execute(
            "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || "
            "'{\"companions\": [{\"tokens\": \"convenience fee\", "
            "\"amount\": 2.5, \"window_days\": 3}]}'::jsonb "
            "WHERE payee = 'Lakeshore Power'")
        add_txn(self.conn, dt.date(2026, 7, 14), 212.0,
                "LAKESHORE POWER EPAY 4417")
        add_txn(self.conn, dt.date(2026, 7, 14), 2.5,
                "LAKESHORE CONVENIENCE FEE")

    def tearDown(self):
        self.conn.close()

    def test_the_paid_rows_name_the_fee_as_the_bills_and_its_own(self):
        r = lenses.month_summary(self.conn, 2026, 7, today=TODAY)
        self.assertEqual(sorted(p["payee"] for p in r["bills"]["paid"]),
                         ["Lakeshore Power",
                          "Lakeshore Power fee · LAKESHORE CONVENIENCE FEE"])

    def test_the_fee_keeps_the_merchant_name_the_household_gave_it(self):
        merchant_dedup.rename(self.conn, "LAKESHORE CONVENIENCE FEE",
                              "Paygate Services")
        r = lenses.month_summary(self.conn, 2026, 7, today=TODAY)
        self.assertIn("Lakeshore Power fee · Paygate Services",
                      [p["payee"] for p in r["bills"]["paid"]])


class AFeeTwoBillsCouldClaimIsTheFirstPaymentsFee(unittest.TestCase):
    """Two bills whose companions both fit one fee row: the row is named by
    the bill whose payment the matcher attached it to, never both."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        for payee, amt in (("Lakeshore Power", 212.0),
                           ("Lakeshore Water", 64.0)):
            add_bill(self.conn, payee, amt, frequency="MONTHLY",
                     next_due=dt.date(2026, 6, 14), by_month_day=14,
                     last_seen=dt.date(2026, 1, 1))
            self.conn.execute(
                "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || "
                "'{\"companions\": [{\"tokens\": \"convenience fee\", "
                "\"amount\": 2.5, \"window_days\": 3}]}'::jsonb "
                "WHERE payee = %s", (payee,))
        add_txn(self.conn, dt.date(2026, 7, 14), 212.0,
                "LAKESHORE POWER EPAY 4417")
        add_txn(self.conn, dt.date(2026, 7, 14), 64.0,
                "LAKESHORE WATER EPAY 4417")
        add_txn(self.conn, dt.date(2026, 7, 14), 2.5,
                "LAKESHORE CONVENIENCE FEE")

    def tearDown(self):
        self.conn.close()

    def test_the_fee_is_named_once_by_the_payment_it_was_attached_to(self):
        from oikonome.engine import budget
        st = budget.month_status(self.conn, TODAY)
        fees = [v for v in st["bill_payments"].values()
                if isinstance(v, dict)]
        # one fee row, attached to one payment (the matcher's own choice)
        self.assertEqual(len(fees), 1)
        self.assertIn(fees[0]["fee_of"], ("Lakeshore Power", "Lakeshore Water"))
        r = lenses.month_summary(self.conn, 2026, 7, today=TODAY)
        named = [p["payee"] for p in r["bills"]["paid"] if " fee · " in p["payee"]]
        self.assertEqual(named,
                         [f"{fees[0]['fee_of']} fee · LAKESHORE CONVENIENCE FEE"])


if __name__ == "__main__":
    unittest.main()
