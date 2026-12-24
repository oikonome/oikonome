"""The net worth trend takes a crypto record's direction from the record's
own dollars. Coinbase names a venue transfer from the other venue's side:
a "pro_deposit" leaves the wallet and a "pro_withdrawal" comes back into
it. Read by its name, every month before the transfer was off by twice its
size. Every figure is invented."""

import datetime as dt
import unittest

from oikonome.engine import reporting
from oikonome.engine.compat import jsonb

from .util import make_db, write_config

D = dt.date
TODAY = D(2026, 9, 15)
COIN = 2000.0


class TheTrendReadsACryptoVenueTransferByItsSign(unittest.TestCase):
    def _trend(self, *rows, eth_now):
        """The trend of a wallet that holds 3,000 of BTC throughout and
        `eth_now` ETH (at COIN each) today, after `rows` of (day, type,
        ETH quantity)."""
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        x = conn.execute
        bal = 3000.0 + eth_now * COIN
        x("INSERT INTO items (id, aggregator, institution_name, access_token)"
          " VALUES ('cb','coinbase','Coinbase','t')")
        x("INSERT INTO accounts (id,item_id,name,type,subtype,balance_current)"
          " VALUES ('wal','cb','Invented Wallet','investment','crypto',%s)",
          (bal,))
        for code, qty, usd in (("BTC", 0.1, 3000.0),
                               ("ETH", eth_now, eth_now * COIN)):
            if qty:
                x("INSERT INTO crypto_holdings (account_id, currency, "
                  "quantity, native_usd) VALUES ('wal',%s,%s,%s)",
                  (code, qty, usd))
        for i, (day, kind, code, qty, usd) in enumerate(
                [(D(2026, 1, 5), "send", "BTC", 0.1, 3000.0)]
                + [(d, k, "ETH", q, q * COIN) for d, k, q in rows]):
            raw = {"type": kind, "status": "completed",
                   "amount": {"amount": str(qty), "currency": code},
                   "native_amount": {"amount": f"{usd:.2f}",
                                     "currency": "USD"}}
            x("""INSERT INTO transactions (id, account_id, date, amount, name,
                                           raw, pending, removed)
                 VALUES (%s,'wal',%s,%s,'row',%s,0,0)""",
              (f"coinbase:{i}", day, -usd, jsonb(raw)))
        cash = sum(-r["b"] if r["type"] == "credit" else r["b"]
                   for r in x("SELECT type, balance_current AS b FROM accounts"
                              " WHERE id <> 'wal'").fetchall())
        return {m: round(v - cash, 2) for m, v in
                reporting._reconstruct_trend(conn, cash + bal, today=TODAY)}

    def test_coins_sent_to_the_other_venue_leave_the_line_flat(self):
        for kind in ("pro_deposit", "exchange_deposit"):
            with self.subTest(kind=kind):
                t = self._trend((D(2026, 1, 6), "send", 8),
                                (D(2026, 5, 20), kind, -8), eth_now=0)
                self.assertEqual(set(t.values()), {3000.0}, t)

    def test_coins_brought_back_leave_the_line_flat(self):
        for kind in ("pro_withdrawal", "exchange_withdrawal"):
            with self.subTest(kind=kind):
                t = self._trend((D(2026, 5, 20), kind, 8), eth_now=8)
                self.assertEqual(set(t.values()), {19000.0}, t)

    def test_bank_money_keeps_its_direction(self):
        self.assertEqual(reporting._transfer_dir(
            {"type": "fiat_deposit", "native_amount": {"amount": "12000"}},
            -12000.0), 12000.0)
        self.assertEqual(reporting._transfer_dir(
            {"type": "fiat_withdrawal",
             "native_amount": {"amount": "-12000"}}, 12000.0), -12000.0)

    def test_a_brokerage_row_is_still_read_by_its_type(self):
        self.assertEqual(reporting._transfer_dir(
            {"type": "ACH Deposit"}, 12000.0), 12000.0)
        self.assertEqual(reporting._transfer_dir(
            {"type": "Withdrawal"}, 12000.0), -12000.0)


if __name__ == "__main__":
    unittest.main()
