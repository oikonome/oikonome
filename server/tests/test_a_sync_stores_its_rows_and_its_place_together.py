"""An ordinary bank sync stores its rows, its removals and its place in the
bank's stream in one step, or none of them.

Stored ahead of the place, a charge that arrived in a sync cut short stayed
in the ledger; withdrawn at the bank before the next try, it was then never
mentioned again, and nothing ever took it out.

A long first import still lands page by page, so its progress shows.
"""

import datetime as dt
import json
import unittest
from unittest import mock

import httpx

from oikonome.sync import base, plaid

from .util import make_db, write_config


def _charge(tid, amount=9.0, **kw):
    return {"transaction_id": tid, "account_id": "a1",
            "date": str(dt.date.today() - dt.timedelta(days=2)),
            "amount": amount, "name": f"SHOP {tid}", "pending": False,
            "pending_transaction_id": None, **kw}


class RowsAndPlaceTogether(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, plaid_client_id="c", plaid_secret="s",
                     plaid_env="sandbox")
        base.upsert_item(self.conn, "i1", "plaid", "Example Credit Union",
                         "access-sandbox-x")

    def _sync(self, pages, fail_on=None):
        def answer(req):
            if req.url.path == "/accounts/get":
                body = {"accounts": [{
                    "account_id": "a1", "name": "Everyday",
                    "type": "depository", "subtype": "checking",
                    "mask": "4411", "balances": {"current": 1.0}}]}
            elif req.url.path == "/transactions/sync":
                n = int(json.loads(req.content).get("cursor") or 0)
                if n == fail_on:
                    return httpx.Response(500, text=json.dumps({
                        "error_code": "INTERNAL_SERVER_ERROR",
                        "error_type": "API_ERROR", "error_message": "x"}))
                body = {"added": [], "modified": [], "removed": [],
                        **pages[n], "has_more": n + 1 < len(pages),
                        "next_cursor": str(n + 1)}
            else:
                return httpx.Response(404, text="{}")
            return httpx.Response(200, text=json.dumps(body))
        return plaid.sync(self.conn, "i1",
                          transport=httpx.MockTransport(answer))

    def _live(self):
        return {r["id"]: r["amount"] for r in self.conn.execute(
            "SELECT id, amount FROM transactions WHERE removed = 0"
        ).fetchall()}

    def _place(self):
        return self.conn.execute("SELECT tx_cursor AS c FROM items "
                                 "WHERE id = 'i1'").fetchone()["c"]

    def test_a_sync_cut_short_leaves_nothing(self):
        with self.assertRaises(plaid.PlaidError):
            self._sync([{"added": [_charge("x")]}, {}], fail_on=1)
        self.assertEqual((self._live(), self._place()), ({}, None))
        # withdrawn meanwhile: the bank no longer mentions it
        self._sync([{"added": [_charge("y")]}, {}])
        self.assertEqual(self._live(), {"y": 9.0})

    def test_a_failure_storing_the_removals_leaves_no_rows_ahead(self):
        self._sync([{"added": [_charge("x")]}])
        real = self._place()
        self.conn.execute("UPDATE items SET tx_cursor = '0'")
        with mock.patch.object(plaid, "mark_removed",
                               side_effect=RuntimeError("cut")):
            with self.assertRaises(RuntimeError):
                self._sync([{"added": [_charge("y")],
                             "removed": [{"transaction_id": "x"}]}])
        self.assertEqual((self._live(), self._place(), real),
                         ({"x": 9.0}, "0", "1"))

    def test_a_later_page_speaks_about_an_earlier_one(self):
        self._sync([{"added": [_charge("x"), _charge("y"), _charge("h",
                                                          pending=True)]},
                    {"modified": [_charge("x", 12.0)],
                     "removed": [{"transaction_id": "y"}]},
                    {"added": [_charge("p", pending_transaction_id="h")],
                     "removed": [{"transaction_id": "h"}]}])
        self.assertEqual(self._live(), {"x": 12.0, "p": 9.0})

    def test_a_long_import_shows_its_progress(self):
        seen = []
        real = plaid.upsert_transactions

        def count(conn, rows):
            n = real(conn, rows)
            seen.append(len(self._live()))
            return n
        with mock.patch.object(plaid, "upsert_transactions", count):
            self._sync([{"added": [_charge(f"x{i}")]} for i in range(6)])
        self.assertEqual(seen[-1], 6)
        self.assertGreater(len(seen), 2)


if __name__ == "__main__":
    unittest.main()
