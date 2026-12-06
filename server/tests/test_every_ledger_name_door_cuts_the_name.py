"""A transaction name (and the detailed category built beside it) is never
stored longer than a real descriptor.

Most doors write the ledger through the shared upsert, which cuts a row's
name to MAX_DESCRIPTOR. The workplace-plan push and the exchange sync
write their rows themselves, building the name from fields the source
sent; a name past the cap would be read word by word on every pass over
that ledger, so those doors cut it to the same length.
"""
import unittest

import httpx

from oikonome.sync import coinbase, plan_csv
from oikonome.sync.base import MAX_DESCRIPTOR

from .test_coinbase import _PEM, KEY_NAME
from .util import make_db, write_config

HEADER = ('"Trade Date","Investments","Ticker","Transaction",'
          '"Transaction Amount","Share Price","Total shares"\n')


class PlanPushCutsTheName(unittest.TestCase):
    def test_a_long_fund_and_type_are_cut(self):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        fund = "Example Index Fund " * 200
        typ = "Contribution " * 200
        csv_text = HEADER + (f'"01/05/2024","{fund}","EXF","{typ}",'
                             f'"100.00","10.00","10"\n')
        plan_csv.import_csv(conn, "403B", csv_text)
        rows = conn.execute(
            "SELECT name, category_detailed FROM transactions").fetchall()
        names = [r["name"] for r in rows]
        self.assertEqual(len(names), 1)
        self.assertLessEqual(len(names[0]), MAX_DESCRIPTOR)
        self.assertIn("Contribution", names[0])
        # the detailed category is built from the same cell
        self.assertLessEqual(len(rows[0]["category_detailed"]),
                             MAX_DESCRIPTOR)


class ExchangeSyncCutsTheName(unittest.TestCase):
    def test_a_long_type_is_cut(self):
        conn = make_db()
        self.addCleanup(conn.close)
        iid = coinbase.link(conn, "long", KEY_NAME, _PEM)
        wallet = {"id": "w-btc", "balance": {"amount": "0.5",
                                             "currency": "BTC"},
                  "currency": {"type": "crypto", "code": "BTC"}}
        txn = {"id": "tx-long", "type": "buy" * 2000, "status": "completed",
               "created_at": "2024-01-05T12:00:00Z",
               "amount": {"amount": "0.1", "currency": "BTC"},
               "native_amount": {"amount": "100.00", "currency": "USD"}}

        def handler(request):
            p = request.url.path
            if p == "/v2/accounts":
                return httpx.Response(200, json={"data": [wallet],
                                                 "pagination": {}})
            if p == "/v2/prices/BTC-USD/spot":
                return httpx.Response(200, json={"data": {"amount": "400"}})
            if p == "/v2/accounts/w-btc/transactions":
                return httpx.Response(200, json={"data": [txn],
                                                 "pagination": {}})
            return httpx.Response(404, text=f"unmocked {p}")

        coinbase.sync(conn, iid, transport=httpx.MockTransport(handler))
        row = conn.execute(
            "SELECT name, category_detailed FROM transactions "
            "WHERE id = 'coinbase:tx-long'").fetchone()
        self.assertIsNotNone(row)
        self.assertLessEqual(len(row["name"]), MAX_DESCRIPTOR)
        self.assertLessEqual(len(row["category_detailed"]), MAX_DESCRIPTOR)


if __name__ == "__main__":
    unittest.main()
