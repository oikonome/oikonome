"""Which restored charge a reconnected bank's row repeats is decided over
the whole sync, not page by page.

The bank delivers a reconnect's backfill in pages, newest first as often as
not. Decided a page at a time, this morning's coffee came in before
yesterday's own re-delivery and was dropped as a copy of it; yesterday's,
its place taken, was then kept as a second charge. The ledger read one
coffee short today and one over yesterday, for good.

What these protect:

  * the page breaks change nothing about which charges are kept;
  * a charge restated later in the same sync is still one charge, as last
    told, and one withdrawn later in it is gone;
  * a sync that fails part-way stores none of it, and the next one lands
    the same ledger;
  * rows near both ends of a long history never load the years between.
"""

import datetime as dt
import json
import unittest

import httpx

from oikonome.sync import adopt, plaid

from .util import make_db, write_config

TODAY = dt.date.today()


def _day(n):
    return TODAY - dt.timedelta(days=n)


def _coffee(tid, days_ago, **kw):
    return {"transaction_id": tid, "account_id": "new-acct",
            "date": str(_day(days_ago)), "amount": 5.25,
            "name": "HAZELNUT HOUSE", "merchant_name": "Hazelnut House",
            "pending": False, "pending_transaction_id": None, **kw}


class AcrossPages(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, plaid_client_id="c", plaid_secret="s",
                     plaid_env="sandbox")
        for iid, status, token in (("old-item", "restored", None),
                                   ("new-item", "ok", "access-sandbox-x")):
            self.conn.execute(
                "INSERT INTO items (id, aggregator, institution_id, "
                "institution_name, status, access_token) VALUES "
                "(%s,'plaid','ins_9','Example Credit Union',%s,%s)",
                (iid, status, token))
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, mask) VALUES "
            "('old-acct','old-item','Everyday','depository','4411')")

    def _restored(self, *days_ago):
        for d in days_ago:
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, "
                "name, pending, removed) VALUES "
                "(%s,'old-acct',%s,5.25,'HAZELNUT HOUSE',0,0)",
                (f"r-{d}", _day(d)))

    def _sync(self, pages, fail_on=None):
        """One sync delivering `pages`, each {added, modified, removed}."""
        def answer(req):
            if req.url.path == "/accounts/get":
                body = {"accounts": [{
                    "account_id": "new-acct", "name": "Everyday",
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
                        "next_cursor": str(n + 1),
                        "transactions_update_status":
                            "HISTORICAL_UPDATE_COMPLETE"}
            else:
                return httpx.Response(404, text="{}")
            return httpx.Response(200, text=json.dumps(body))
        return plaid.sync(self.conn, "new-item",
                          transport=httpx.MockTransport(answer))

    def _days(self):
        return sorted((TODAY - r["date"]).days for r in self.conn.execute(
            "SELECT date FROM transactions WHERE account_id = 'new-acct' "
            "AND removed = 0").fetchall())

    def test_a_new_charge_a_page_before_its_look_alike_is_kept(self):
        self._restored(3, 2, 1)
        self._sync([{"added": [_coffee(f"p-{d}", d)]} for d in (0, 1, 2, 3)])
        self.assertEqual(self._days(), [0, 1, 2, 3])

    def test_a_charge_restated_later_in_the_sync_is_one_charge(self):
        """Seen as two, it would use up two restored rows, and the second
        look-alike's own re-delivery would be kept as a new charge."""
        self._restored(2, 1)
        self._sync([{"added": [_coffee("p-1", 1), _coffee("p-0", 0)]},
                    {"modified": [_coffee("p-1", 1),
                                  _coffee("p-0", 0, amount=6.0)]},
                    {"added": [_coffee("p-2", 2)]}])
        self.assertEqual(self._days(), [0, 1, 2])
        self.assertEqual(self.conn.execute(
            "SELECT amount FROM transactions WHERE id = 'p-0'"
        ).fetchone()["amount"], 6.0)

    def test_a_charge_withdrawn_later_in_the_sync_is_gone(self):
        self._restored(1)
        self._sync([{"added": [_coffee("p-0", 0), _coffee("p-1", 1)]},
                    {"removed": [{"transaction_id": "p-0"}]}])
        self.assertEqual(self._days(), [1])

    def test_a_charge_added_and_withdrawn_in_one_sync_takes_no_restored_row(
            self):
        """Taken for the restored charge, the withdrawn one would hand it
        its id, and the withdrawal would then take the restored charge."""
        self._restored(1)
        self._sync([{"added": [_coffee("p-0", 0)]},
                    {"removed": [{"transaction_id": "p-0"}]}])
        self.assertEqual(self._days(), [1])

    def test_a_restored_charge_the_bank_withdraws_in_that_sync_goes(self):
        """Nothing but this run says it was withdrawn: kept, it would count
        as spending for good."""
        self._restored(3, 1)
        self._sync([{"added": [_coffee("p-1", 1), _coffee("p-3", 3)]},
                    {"removed": [{"transaction_id": "p-1"}]}])
        self.assertEqual(self._days(), [3])

    def test_a_withdrawn_twin_of_a_standing_charge_takes_nothing(self):
        """Named so that by id alone the withdrawn one would choose first."""
        self._restored(1)
        self._sync([{"added": [_coffee("a-gone", 1), _coffee("p-1", 1)]},
                    {"removed": [{"transaction_id": "a-gone"}]}])
        self.assertEqual(self._days(), [1])

    def test_a_withdrawn_twin_takes_no_row_a_file_brought(self):
        """The statement's row stands for the charge that stands: the
        import guard already dropped that one as covered by it."""
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name, "
            "pending, removed) VALUES ('csv:a','old-acct',%s,5.25,"
            "'HAZELNUT HOUSE',0,0)", (_day(1),))
        self._sync([{"added": [_coffee("p-1", 1), _coffee("p-x", 1)]},
                    {"removed": [{"transaction_id": "p-x"}]}])
        self.assertEqual(self._days(), [1])

    def test_a_withdrawn_hold_is_not_the_posted_charge_of_its_day(self):
        self._restored(1)
        self._sync([{"added": [_coffee("p-h", 1, pending=True)]},
                    {"removed": [{"transaction_id": "p-h"}]}])
        self.assertEqual(self._days(), [1])

    def test_a_charge_from_long_ago_withdrawn_in_that_sync_goes(self):
        self._restored(200, 199, 1)
        self._sync([{"added": [_coffee("p-1", 1), _coffee("p-199", 199),
                               _coffee("p-200", 200)]},
                    {"removed": [{"transaction_id": "p-200"}]}])
        self.assertEqual(self._days(), [1, 199])

    def test_a_sync_cut_short_lands_the_same_ledger_when_run_again(self):
        self._restored(3, 2, 1)
        pages = [{"added": [_coffee(f"p-{d}", d)]} for d in (0, 1, 2, 3)]
        with self.assertRaises(plaid.PlaidError):
            self._sync(pages, fail_on=2)
        self.assertEqual(self._days(), [1, 2, 3])
        self._sync(pages)
        self.assertEqual(self._days(), [0, 1, 2, 3])

    def test_the_years_between_two_ends_are_not_read(self):
        days = adopt._within_reach([_day(3000), _day(1)])
        self.assertEqual(len(days), 14)
        self.assertEqual((days[0], days[-1]), (_day(3003), _day(-2)))


if __name__ == "__main__":
    unittest.main()
