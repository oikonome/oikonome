"""A merchant offer on the Bills page counts what the ledger counts.

The row reads "<n> charges under <merchant>, last <date>". A charge the
feed withdrew, one a re-link superseded and the second feed of a card
linked to another are not on the ledger, so they are not among the n and
cannot be the "last". The summaries for every offer on the page are read
together, so the page's cost does not grow with the number of offers.
"""

import datetime as dt
import unittest

from oikonome.engine import bills, links

from .util import TODAY, add_txn, make_db, write_config


class _Counting:
    def __init__(self, conn):
        self._conn = conn
        self.queries = 0

    def execute(self, *a, **kw):
        self.queries += 1
        return self._conn.execute(*a, **kw)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _merchant(conn, name):
    return conn.execute(
        "INSERT INTO merchants (name) VALUES (%s)"
        " RETURNING id", (name,)).fetchone()["id"]


def _file(conn, txn_id, mid):
    conn.execute("UPDATE transactions SET merchant_id=%s WHERE id=%s",
                 (mid, txn_id))


def _offer(pid, name, bill="Brightline Water"):
    return {"id": pid, "payee": name,
            "evidence": {"merchant_name": name, "bill_payee": bill}}


class MerchantOfferCountsTheLiveLedgerOnce(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('card2','it1','Second Feed Card',"
            "'credit','credit card',250)")
        links.create(self.conn, ["card", "card2"])
        self.assertEqual(links.shadow_ids(self.conn), ["card2"])
        mid = _merchant(self.conn, "Brightline")
        day = TODAY - dt.timedelta(days=40)
        live = [add_txn(self.conn, day + dt.timedelta(days=i), 30.0,
                        "BRIGHTLINE UTIL") for i in range(3)]
        gone = add_txn(self.conn, TODAY - dt.timedelta(days=2), 30.0,
                       "BRIGHTLINE UTIL")
        self.conn.execute("UPDATE transactions SET removed=1 WHERE id=%s",
                          (gone,))
        copy = add_txn(self.conn, TODAY - dt.timedelta(days=1), 30.0,
                       "BRIGHTLINE UTIL", account="card2")
        for t in (*live, gone, copy):
            _file(self.conn, t, mid)
        self.last = day + dt.timedelta(days=2)
        other = _merchant(self.conn, "Harbor Gas")
        _file(self.conn, add_txn(self.conn, day, 12.0, "HARBOR GAS"), other)

    def tearDown(self):
        self.conn.close()

    def test_withdrawn_and_linked_copy_rows_are_not_counted(self):
        self.assertEqual(
            bills.merchant_offer_summary(self.conn, _offer(1, "Brightline")),
            f"3 charges under Brightline, last {self.last:%m/%d/%y}")

    def test_every_offer_is_read_in_a_fixed_number_of_queries(self):
        offers = [_offer(i, n) for i, n in
                  enumerate(["Brightline", "Harbor Gas", "Nobody Here"] * 4)]
        # the linked-account set is remembered per checkout; read it first
        # so both counts below are the offers' own queries
        links.shadow_ids(self.conn)
        one = _Counting(self.conn)
        bills.merchant_offer_summaries(one, offers[:1])
        counted = _Counting(self.conn)
        got = bills.merchant_offer_summaries(counted, offers)
        self.assertEqual(counted.queries, one.queries)
        self.assertEqual(got[0], f"3 charges under Brightline, "
                                 f"last {self.last:%m/%d/%y}")
        self.assertTrue(got[1].startswith("1 charge under Harbor Gas, last "))
        self.assertEqual(got[2], "0 charges under Nobody Here")
        self.assertEqual(len(got), len(offers))


if __name__ == "__main__":
    unittest.main()
