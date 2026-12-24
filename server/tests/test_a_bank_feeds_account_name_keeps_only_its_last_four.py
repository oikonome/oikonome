"""An account name a bank feed sends with the full number in it is stored
with the last four only, in the name and in the raw record beside it; the
mask is still read from the whole name. A date or a year in the name is no
number and stays. Names stored before that are cut
by `oikonome migrate`, since a disconnected bank has no next pull, and a
restore cuts those an older archive carries.
"""

import csv
import io
import json
import unittest
import zipfile

import httpx

from oikonome.sync import base, card_number, restore, simplefin

from .util import make_db, write_config

NUMBER = "000400050006"


class FeedAccountNames(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _row(self, aid):
        return self.conn.execute("SELECT name, mask, raw FROM accounts "
                                 "WHERE id=%s", (aid,)).fetchone()

    def test_a_pull_stores_the_last_four(self):
        payload = {"accounts": [
            {"id": "a1", "name": f"Checking ({NUMBER})",
             "org": {"name": "Demo Bank"}, "transactions": []},
            {"id": "a2", "name": "Savings (4321)",
             "org": {"name": "Demo Bank"}, "transactions": []}]}
        simplefin.sync(self.conn, "sfin-demo",
                       "https://u:p@bridge.test/simplefin",
                       transport=httpx.MockTransport(
                           lambda r: httpx.Response(
                               200, text=json.dumps(payload))))
        row = self._row("a1")
        self.assertEqual(row["name"], "Checking (…0006)")
        self.assertEqual(row["mask"], "0006")
        self.assertNotIn(NUMBER, json.dumps(row["raw"]))
        self.assertEqual(self._row("a2")["name"], "Savings (4321)")

    def _store(self, aid, name, raw="{}"):
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, raw) VALUES "
            "(%s,'mx-m',%s,'depository',%s)", (aid, name, raw))

    def test_dates_and_years_are_never_cut(self):
        kept = ("Savings 20240115", "Savings 01152024", "CD 15012024",
                "CD 2024-2025 2026-2027", "CD 20242025", "Plan 2024 2025",
                "CD 0115 2024 0115 2025", "CD 03/15/2025 - 09/15/2025",
                "CD 20240115-20250115", "CD 2024011520250115", "Savings (4321)", "2024-2025-2026")
        base.upsert_item(self.conn, "mx-m", "mx", "Demo Bank", None)
        for i, name in enumerate(kept):
            base.upsert_accounts(self.conn, "mx-m", [base.Account(
                id=f"k{i}", name=name, type="depository",
                raw={"name": name})])
            with self.subTest(name=name):
                self.assertEqual(self._row(f"k{i}")["name"], name)
        base.cut_feed_account_names(self.conn)
        for i, name in enumerate(kept):
            with self.subTest(name=name):
                self.assertEqual(self._row(f"k{i}")["name"], name)
                self.assertEqual(self._row(f"k{i}")["raw"], {"name": name})

    def test_a_number_beside_a_year_is_cut_and_the_year_kept(self):
        for name, cut in (
                ("CD 2024-2025 4000 0000 0000 0002", "CD 2024-2025 …0002"),
                ("Card 4000-0000-0000-0002 2025", "Card …0002 2025"),
                ("Card 4000 0000 0000 2024", "Card …2024"),
                ("Card 4000_0000_0000_0002", "Card …0002"),
                ("Card 3000 000000 00004", "Card …0004"),
                (f"Savings 20240115 {NUMBER}", "Savings 20240115 …0006"),
                ("Checking 99887766", "Checking …7766")):
            with self.subTest(name=name):
                self.assertEqual(card_number.cut_bank_name(name), cut)
                self.assertEqual(card_number.cut_bank_name(cut), cut)

    def test_names_already_stored_are_cut_once(self):
        base.upsert_item(self.conn, "mx-m", "mx", "Demo Bank", None)
        # a figure no double holds exactly, beside the name
        big = "123456789012345678901234567890.123456789"
        self._store("b1", f"Checking {NUMBER}",
                    f'{{"name": "Checking {NUMBER}", "kept": {big}}}')
        self._store("b2", "Plain", f'{{"nickname": "Rainy day {NUMBER}"}}')
        self._store("b3", "Plain", "[1]")
        # eight digits may be anything; the next pull decides
        self._store("b4", "Checking 99887766")
        self.assertEqual(base.cut_feed_account_names(self.conn), 3)
        self.assertEqual(self._row("b1")["name"], "Checking …0006")
        self.assertEqual(self._row("b1")["raw"]["name"], "Checking …0006")
        self.assertEqual(self.conn.execute(
            "SELECT raw->>'kept' AS k FROM accounts WHERE id='b1'"
        ).fetchone()["k"], big)
        self.assertEqual(self._row("b2")["raw"],
                         {"nickname": "Rainy day …0006"})
        self.assertEqual(self._row("b4")["name"], "Checking 99887766")
        self.assertEqual(base.cut_feed_account_names(self.conn), 0)

    def test_the_sweep_writes_in_a_few_statements_however_many_names(self):
        base.upsert_item(self.conn, "mx-m", "mx", "Demo Bank", None)
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, raw) "
            "SELECT 'n' || i, 'mx-m', 'Checking ' || (900000000000 + i), "
            "'depository', '{}' FROM generate_series(1, 2000) i")
        sent = []

        class Counting:
            def execute(_, sql, *a):
                sent.append(sql)
                return self.conn.execute(sql, *a)
        self.assertEqual(base.cut_feed_account_names(Counting()), 2000)
        self.assertEqual(len(sent), 2)

    def test_migrate_cuts_a_household_that_only_has_bank_names(self):
        from oikonome.db import migrate, tenancy
        base.upsert_item(self.conn, "mx-m", "mx", "Demo Bank", None)
        self._store("b1", f"Checking {NUMBER}")
        admin = tenancy.admin_connect()
        try:
            migrate.key_numbered_file_rows(admin, "apppass")
        finally:
            admin.close()
        self.assertEqual(self._row("b1")["name"], "Checking …0006")

    def test_a_restore_cuts_the_names_an_older_archive_carries(self):
        text = f"Checking {NUMBER}"
        raw = json.dumps({"name": text, "official_name": text,
                          "nickname": text, "balance": 12})
        members = {
            "items.csv": [["id", "aggregator", "institution_name"],
                          ["mx-m", "mx", "Demo Bank"]],
            "accounts.csv": [
                ["id", "item_id", "name", "official_name", "display_name",
                 "type", "raw"],
                ["r1", "mx-m", text, text, "", "depository", raw],
                # its connection is not in the archive
                ["r2", "mx-gone", text, text, "", "depository", raw],
                ["r3", "mx-m", "Savings 20240115", "CD 2024-2025 2026-2027",
                 "", "depository", "{}"]]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, rows in members.items():
                out = io.StringIO()
                csv.writer(out).writerows(rows)
                z.writestr(name, out.getvalue())
        restore.restore_zip(self.conn, buf.getvalue())
        rows = {r["id"]: r for r in self.conn.execute(
            "SELECT id, item_id, name, official_name, raw FROM accounts"
        ).fetchall()}
        self.assertIsNone(rows["r2"]["item_id"])
        for aid in ("r1", "r2"):
            with self.subTest(aid=aid):
                r = rows[aid]
                self.assertEqual({r["name"], r["official_name"],
                                  r["raw"]["name"], r["raw"]["official_name"],
                                  r["raw"]["nickname"]}, {"Checking …0006"})
                self.assertEqual(r["raw"]["balance"], 12)
        self.assertEqual(rows["r3"]["name"], "Savings 20240115")
        self.assertEqual(rows["r3"]["official_name"], "CD 2024-2025 2026-2027")

    def test_migrate_cuts_an_account_whose_connection_is_gone(self):
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, raw) VALUES "
            "('g1', NULL, %s, 'depository', '{}')", (f"Checking {NUMBER}",))
        self.assertEqual(base.cut_feed_account_names(self.conn), 1)
        self.assertEqual(self._row("g1")["name"], "Checking …0006")


if __name__ == "__main__":
    unittest.main()
