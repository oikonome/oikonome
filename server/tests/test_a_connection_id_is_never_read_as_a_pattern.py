"""A connection's id is matched as text, never as a pattern.

An archive or a connections file brings item ids as they were written.
Looking for a SimpleFIN bridge's banks by `LIKE id || ':%'` let an id
holding a wildcard name every other bank as its own: deleting that one
leftover connection deleted their accounts and history with it.
"""

import unittest

from oikonome.sync import base

from .util import make_db, write_config


class ConnectionIdIsText(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        for item, agg, acct in (("simplefin:demo", "simplefin-org", "live"),
                                ("%", "simplefin", "old"),
                                ("%:kid", "simplefin-org", "kid")):
            base.upsert_item(self.conn, item, agg, "Demo Bank", None)
            base.upsert_accounts(self.conn, item, [base.Account(
                id=acct, name="Everyday", type="depository")])

    def tearDown(self):
        self.conn.close()

    def _status(self, item):
        return self.conn.execute("SELECT status FROM items WHERE id=%s",
                                 (item,)).fetchone()["status"]

    def test_a_delete_takes_only_the_connections_own_banks(self):
        self.assertEqual(sorted(base.item_account_ids(self.conn, "%")),
                         ["kid", "old"])
        base.purge_item_accounts(self.conn, "%")
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM accounts WHERE id='live'").fetchone())

    def test_a_disconnect_stops_only_the_connections_own_banks(self):
        base.disconnect_item(self.conn, "%")
        self.assertEqual(self._status("%:kid"), "archived")
        self.assertEqual(self._status("simplefin:demo"), "ok")


if __name__ == "__main__":
    unittest.main()
