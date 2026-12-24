"""MX decides what it sends, so only named fields of its objects are kept
in `raw`. Rows stored before that rule kept everything: a person's name on
an insurance account, an address, a memo. A pull reaches back a month and a
disconnected bank has none, so `oikonome migrate` cuts what is stored and a
restore cuts what an older archive carries. What the app itself noted on
the row stays, and so does what Plaid Enrich was paid to say about it.
"""

import csv
import io
import json
import unittest
import zipfile

from oikonome.sync import base, mx, restore

from .util import make_db, write_config

ACCOUNT = {"guid": "A1", "name": "Home policy", "balance": 12.5,
           "insured_name": "Avery Lindqvist",
           "property_address": "1 Invented Way"}
KEPT_ACCOUNT = {"guid": "A1", "name": "Home policy", "balance": 12.5}
TXN = {"guid": "T1", "amount": 7.25, "description": "PAPER SUPPLY",
       "category": "Shopping", "memo": "for Avery Lindqvist",
       "location": {"address": "1 Invented Way"}}
KEPT_TXN = {"guid": "T1", "amount": 7.25, "description": "PAPER SUPPLY",
            "category": "Shopping"}
NOTES = {"_enrich_unknown_at": "2026-01-02T00:00:00+00:00",
         "feed_removed_at": "2026-01-03T00:00:00+00:00"}
ENRICHED = {"_enriched_at": "2026-01-02T00:00:00+00:00",
            "website": "paper.example", "location": {"city": "Sampleton"}}

# another feed's record is not MX's to cut
OTHERS = {"id": "1", "insured_name": "Avery Lindqvist"}
ACCOUNTS = {"mx-A1": ACCOUNT, "sfin-1": OTHERS}
TXNS = {"mx:T1": TXN, "mx:T2": {**TXN, **NOTES},
        "mx:T3": {**TXN, **ENRICHED}, "sfin:T4": TXN}
WANT = {"mx:T1": KEPT_TXN, "mx:T2": {**KEPT_TXN, **NOTES},
        "mx:T3": {**KEPT_TXN, **ENRICHED}, "sfin:T4": TXN}


class StoredMxRecords(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def _store(self):
        base.upsert_item(self.conn, "mx-m", "mx", "Demo Bank", None)
        self.conn.execute("UPDATE items SET status = 'archived'")
        for aid, raw in ACCOUNTS.items():
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, raw) "
                "VALUES (%s, 'mx-m', 'Home policy', 'other', %s)",
                (aid, json.dumps(raw)))
        for tid, raw in TXNS.items():
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, "
                "name, raw) VALUES (%s, 'mx-A1', '2025-03-04', 7.25, "
                "'PAPER SUPPLY', %s)", (tid, json.dumps(raw)))

    def _raws(self, table):
        return {r["id"]: r["raw"] for r in self.conn.execute(
            f"SELECT id, raw FROM {table}").fetchall()}

    def _check(self):
        got = self._raws("accounts")
        self.assertEqual(got["mx-A1"], KEPT_ACCOUNT)
        self.assertEqual(got["sfin-1"], OTHERS)
        self.assertEqual(self._raws("transactions"), WANT)

    def test_migrate_cuts_a_disconnected_banks_rows(self):
        from oikonome.db import migrate, tenancy
        self._store()
        admin = tenancy.admin_connect()
        try:
            migrate.key_numbered_file_rows(admin, "apppass")
        finally:
            admin.close()
        self._check()

    def test_the_sweep_writes_each_row_once_in_batches(self):
        self._store()
        # a figure no double holds exactly stays as it is
        big = "123456789012345678901234567890.123456789"
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name, "
            "raw) SELECT 'mx:n' || i, 'mx-A1', '2025-03-04', 1, 'x', "
            f"'{{\"amount\": {big}, \"memo\": \"m\"}}' "
            "FROM generate_series(1, 25) i")
        self.assertEqual(mx.cut_stored_raws(self.conn, batch=10), 1 + 3 + 25)
        self.assertEqual(self.conn.execute(
            "SELECT DISTINCT raw::text AS r FROM transactions "
            "WHERE id LIKE 'mx:n%'").fetchall(),
            [{"r": f'{{"amount": {big}}}'}])
        self.assertEqual(mx.cut_stored_raws(self.conn), 0)

    def test_a_restore_cuts_an_older_archives_rows(self):
        members = {
            "accounts.csv": [["id", "item_id", "name", "type", "raw"], *(
                [aid, "mx-m", "Home policy", "other", json.dumps(raw)]
                for aid, raw in ACCOUNTS.items())],
            "transactions.csv": [
                ["id", "account_id", "date", "amount", "name", "raw"], *(
                    [tid, "mx-A1", "2025-03-04", "7.25", "PAPER SUPPLY",
                     json.dumps(raw)] for tid, raw in TXNS.items())]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, rows in members.items():
                out = io.StringIO()
                csv.writer(out).writerows(rows)
                z.writestr(name, out.getvalue())
        restore.restore_zip(self.conn, buf.getvalue())
        self._check()


if __name__ == "__main__":
    unittest.main()
