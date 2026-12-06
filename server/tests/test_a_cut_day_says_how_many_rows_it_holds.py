"""A day divider never claims rows the page does not show. The server
sends each listed day's whole-day row count (TxnPage.day_rows) beside its
whole-day spend, over the same result set: a day a page boundary cuts in
two says "2 of 3 transactions shown" rather than letting the whole day's
spend read as the sum of the two rows under it."""

import datetime as dt
import unittest

from .util import add_txn, make_db, write_config


def _payload(conn, **kw):
    import oikonome.web.app  # noqa: F401
    from oikonome.web import api_ledger
    return api_ledger._transactions_payload(conn, **kw)


class WholeDayRowCountTests(unittest.TestCase):
    DAY = dt.date(2026, 4, 18)

    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        for amt in (90.0, 60.0, 30.0):
            add_txn(c, self.DAY, amt, f"BRAMBLE MARKET {int(amt)}",
                    primary="FOOD_AND_DRINK", account="card")
        # the same day, outside the search below
        add_txn(c, self.DAY, 45.0, "TINDERLEAF HARDWARE", account="card")
        add_txn(c, self.DAY - dt.timedelta(days=1), 20.0, "BRAMBLE MARKET EVE",
                primary="FOOD_AND_DRINK", account="card")
        c.commit()

    def test_a_search_page_cut_inside_a_day_counts_the_whole_day(self):
        key = self.DAY.isoformat()
        first = _payload(self.conn, q="bramble market", per_page=2)
        self.assertEqual(len(first["rows"]), 2)
        self.assertTrue(all(r["date"][:10] == key for r in first["rows"]))
        # three matching rows that day; the hardware row is not in the
        # result, so it is not counted (the spend follows the same rule)
        self.assertEqual(first["day_rows"], {key: 3})
        self.assertEqual(first["day_spend"], {key: 180.0})
        second = _payload(self.conn, q="bramble market", per_page=2, page=2)
        self.assertEqual(second["day_rows"][key], 3)
        self.assertEqual(
            second["day_rows"][(self.DAY - dt.timedelta(days=1)).isoformat()],
            1)
        self.assertEqual(set(second["day_rows"]), set(second["day_spend"]))

    def test_a_month_counts_every_listed_row_of_the_day(self):
        page = _payload(self.conn, y=2026, m=4)
        key = self.DAY.isoformat()
        self.assertEqual(page["day_rows"][key], 4)
        self.assertEqual(page["day_rows"][key], sum(
            1 for r in page["rows"] if r["date"][:10] == key))
        self.assertEqual(set(page["day_rows"]), set(page["day_spend"]))


if __name__ == "__main__":
    unittest.main()
