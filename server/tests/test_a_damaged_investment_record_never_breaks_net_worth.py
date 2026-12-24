"""An investment record whose inner figure is no usable number is read
without that figure, and Net Worth still answers.

A restored archive and the coin collector's push both store a record's
own document as it came, so a figure inside it can be text, NaN, a run of
digits past what a double holds, or missing. Each reader skips what it
cannot read; the rest of the record, and every other account, counts.

Figures and names are invented.
"""
import datetime as dt
import json
import math
import unittest

from oikonome.engine import reporting
from oikonome.engine.compat import jsonb
from oikonome.sync import plan_csv

from .util import add_txn, make_db, write_config

TODAY = dt.date(2026, 7, 15)
WIDE = "9" * 400


class _Investments(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def _account(self, aid, *, aggregator, subtype, balance):
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_name, "
            "access_token) VALUES (%s,%s,'Example House','tok')",
            (f"i-{aid}", aggregator))
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,%s,%s,'investment',%s,%s)",
            (aid, f"i-{aid}", aid, subtype, balance))

    def _row(self, aid, day, raw, amount=0.0):
        tid = add_txn(self.conn, day, amount, "RECORD", account=aid,
                      primary="TRANSFER_IN")
        self.conn.execute("UPDATE transactions SET raw = %s WHERE id = %s",
                          (jsonb(raw), tid))
        return tid

    def _networth(self) -> dict:
        got = reporting.compute_networth(self.conn, today=TODAY)
        json.dumps(got, allow_nan=False, default=str)
        return got


class DamagedFigures(_Investments):
    def test_a_figure_past_a_bound_or_no_number_is_no_figure(self):
        for bad in ("NaN", "inf", math.nan, -math.inf, WIDE, int(WIDE),
                    1e300, "x", None, True, [], {}):
            self.assertIsNone(reporting._f(bad), repr(bad)[:40])
        self.assertEqual(reporting._f("12.5"), 12.5)
        self.assertEqual(reporting._f(-3), -3.0)

    def test_net_worth_answers_over_unusable_coin_records(self):
        self._account("coin", aggregator="coinbase", subtype="crypto",
                      balance=900)
        self.conn.execute(
            "INSERT INTO crypto_holdings (account_id, currency, quantity, "
            "native_usd) VALUES ('coin','BTC',0.01,900)")
        usd = {"amount": "20.00", "currency": "USD"}
        self._row("coin", TODAY - dt.timedelta(days=150),
                  {"amount": {"amount": "0.01", "currency": "BTC"},
                   "native_amount": usd})
        for raw in (
                {"amount": {"amount": "NaN", "currency": "BTC"},
                 "native_amount": usd},
                {"amount": {"amount": WIDE, "currency": "BTC"},
                 "native_amount": usd},
                {"amount": {"amount": "1e-320", "currency": "BTC"},
                 "native_amount": usd},
                {"units": "nan", "ticker": "BTC", "unitprice": "5"},
                {"shares": 1e300, "price": 1e300, "symbol": "BTC"},
                {"shares": "inf", "price": "-inf", "symbol": "BTC"}):
            with self.subTest(raw=str(raw)[:70]):
                tid = self._row("coin", TODAY - dt.timedelta(days=40), raw)
                got = self._networth()
                self.assertTrue(all(math.isfinite(v)
                                    for _m, v in got["trend"]))
                self.conn.execute("DELETE FROM transactions WHERE id = %s",
                                  (tid,))

    def test_a_coin_record_naming_no_currency_is_no_security(self):
        for amount in ({"amount": "1"}, {"amount": "1", "currency": ["BTC"]},
                       {"amount": "1", "currency": None}):
            got = reporting._security({
                "native_amount": {"amount": "1", "currency": "USD"},
                "amount": amount})
            self.assertFalse(got and got[0], amount)

    def test_a_managed_accounts_fee_reads_past_such_a_record(self):
        self._account("robo", aggregator="plaid", subtype="ira", balance=500)
        self._row("robo", TODAY - dt.timedelta(days=30), {
            "native_amount": {"amount": "1", "currency": "USD"},
            "amount": {"amount": "1"}})
        self.assertIsInstance(reporting._managed_fee_by_year(
            self.conn, ["robo"], 0.01, TODAY), dict)

    def test_a_holdings_basis_in_text_is_read_or_left_out(self):
        self._account("brk", aggregator="plaid", subtype="brokerage",
                      balance=700)
        for basis, want in (("550.0", 550.0), (550, 550.0), ("N/A", 700.0),
                            ("NaN", 700.0), (True, 700.0), ([1], 700.0)):
            with self.subTest(basis=basis):
                self.conn.execute(
                    "INSERT INTO holdings (account_id, symbol, quantity, "
                    "price, value, as_of, raw) VALUES ('brk','EXFD',7,100,"
                    "700,now(),%s) ON CONFLICT (tenant_id, account_id, "
                    "symbol) DO UPDATE SET raw = EXCLUDED.raw",
                    (jsonb({"cost_basis": basis}),))
                row, = reporting._brokerage_pl(self.conn)
                self.assertEqual(row["basis"], want)
                self._networth()

    def test_a_plan_contribution_that_is_no_number_is_left_out(self):
        self._account("plan", aggregator="plan_csv", subtype="401k",
                      balance=900)
        day = TODAY - dt.timedelta(days=60)
        for amount in (300, "N/A", None, WIDE, {"a": 1}, "40"):
            self._row("plan", day, {"type": "Contribution",
                                    "amount": amount})
        row, = reporting._retirement_pl(self.conn)
        self.assertEqual(row["contributed"], 340.0)
        self._networth()


class PlanImport(unittest.TestCase):
    def test_a_later_plan_import_reads_past_a_figure_in_text(self):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        head = ("Trade Date,Investments,Ticker,Transaction,"
                "Transaction Amount,Share Price,Total Shares\n")
        plan_csv.import_csv(conn, "401K", head
                            + "01/05/2026,Example Fund,EXFD,Contribution,"
                              "100,10,10\n"
                            + "02/05/2026,Example Fund,EXFD,Contribution,"
                              "120,12,10\n")
        rows = conn.execute("SELECT id, raw FROM transactions "
                            "ORDER BY date").fetchall()
        self.assertEqual(len(rows), 2)
        conn.execute("UPDATE transactions SET raw = %s WHERE id = %s",
                     (jsonb({**rows[0]["raw"], "shares": "N/A",
                             "price": "N/A"}), rows[0]["id"]))
        conn.execute("UPDATE transactions SET raw = %s WHERE id = %s",
                     (jsonb({**rows[1]["raw"], "shares": "10.0"}),
                      rows[1]["id"]))
        plan_csv.import_csv(conn, "401K", head
                            + "03/05/2026,Example Fund,EXFD,Contribution,"
                              "130,13,10\n")
        held = conn.execute("SELECT quantity, price FROM holdings").fetchone()
        self.assertEqual((held["quantity"], held["price"]), (20.0, 13.0))


if __name__ == "__main__":
    unittest.main()
