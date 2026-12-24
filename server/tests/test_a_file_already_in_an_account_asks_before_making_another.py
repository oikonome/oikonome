"""A folder import asks before it makes a new account for transactions an
account of that kind already holds.

Which account a file fills is read from its name, and names fail: a file is
renamed, an account was filled by the bank's own feed, a record is lost in a
restore. The file's own rows then say what its name cannot. Filed unasked
into a new account, the whole history counts twice.
"""

import time
import unittest

from oikonome.web import bulk_import

from .bulk_job_util import submit_and_run
from .test_ofximport import OFX
from .test_pdfimport import make_layout_pdf
from .util import make_db, write_config

HEAD = "Date,Description,Amount\n"
SHOPS = ("MAPLE GROCER", "HILL BAKERY", "RIVER FUEL", "OAK BOOKS",
         "PINE PHARMACY", "CEDAR CAFE", "ELM HARDWARE", "BIRCH TOYS",
         "ASH FLORIST", "WILLOW DINER")


def _rows(shops=SHOPS, month=3):
    return [(f"2021-{month:02d}-{i + 1:02d}", s, 11.25 + 3 * i)
            for i, s in enumerate(shops)]


def _csv(rows):
    return (HEAD + "".join(f"{d},{s},-{a:.2f}\n" for d, s, a in rows)
            + "2021-03-28,PAYDAY,900.00\n").encode()


class AFileAlreadyInAnAccountAsks(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.addCleanup(self.conn.close)

    def _run(self, plan):
        got = submit_and_run(self.conn, plan["token"], plan["files"])
        return got

    def _land(self, name, data):
        plan = bulk_import.analyze(self.conn, [(name, data)])
        got = self._run(plan)
        self.assertTrue(got[0]["ok"], got)
        return got[0]["account_id"]

    def _linked(self, type_="depository"):
        self.conn.execute("INSERT INTO items (id, aggregator, institution_name)"
                          " VALUES ('it', 'plaid', 'Example Bank')")
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type)"
            " VALUES ('fed', 'it', 'Everyday', %s)", (type_,))
        for i, (d, s, a) in enumerate(_rows()):
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, name)"
                " VALUES (%s, 'fed', %s, %s, %s)",
                (f"p{i}", d, a, s.title() + " #12"))

    def _asked(self, name, data):
        plan = bulk_import.analyze(self.conn, [(name, data)])
        f = plan["files"][0]
        self.assertEqual((f["account_id"], f["new_account_name"]), (None, ""))
        self.assertIn("already in", f["note"])
        return plan, f

    def _count(self):
        return self.conn.execute("SELECT count(*) AS n FROM transactions"
                                 " WHERE removed = 0").fetchone()["n"]

    def test_the_same_rows_under_another_name_ask(self):
        aid = self._land("lakeside.csv", _csv(_rows()))
        held = self._count()
        plan, f = self._asked("north.csv", _csv(_rows()))
        self.assertEqual([c["name"] for c in f["choices"]],
                         ["Lakeside", "North (a new account)"])
        with self.assertRaises(ValueError):
            self._run(plan)
        f["account_id"] = aid
        self.assertEqual(self._run(plan)[0]["imported"], 0)
        self.assertEqual(self._count(), held)

    def test_answering_another_account_makes_one(self):
        self._land("lakeside.csv", _csv(_rows()))
        plan, f = self._asked("north.csv", _csv(_rows()))
        f["account_id"] = f["choices"][-1]["id"]
        got = self._run(plan)
        self.assertEqual((got[0]["ok"], got[0]["imported"]), (True, 11))

    def test_a_bank_feeds_account_worded_its_own_way_asks(self):
        self._linked()
        _, f = self._asked("north.csv", _csv(_rows()))
        self.assertEqual(f["choices"][0]["id"], "fed")

    def test_an_account_stored_with_the_other_sign_asks(self):
        """The first import's sign was set by hand; the plan's guess for the
        same file is the other one."""
        plan = bulk_import.analyze(self.conn, [("lakeside.csv",
                                                _csv(_rows()))])
        plan["files"][0]["amount_sign"] = "plaid"
        self.assertTrue(self._run(plan)[0]["ok"])
        self._asked("north.csv", _csv(_rows()))

    def test_every_kind_of_file_is_read(self):
        self._linked()
        rows = _rows()
        qif = "!Type:Bank\n" + "".join(
            f"D{d[5:7]}/{d[8:]}/{d[:4]}\nT-{a:.2f}\nP{s}\n^\n"
            for d, s, a in rows)
        head, _, rest = OFX.decode().partition("<STMTTRN>")
        ofx = head + "".join(
            f"<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>{d.replace('-', '')}"
            f"<TRNAMT>-{a:.2f}<FITID>f{i}<NAME>{s}</STMTTRN>"
            for i, (d, s, a) in enumerate(rows)
            ) + rest[rest.rindex("</STMTTRN>") + len("</STMTTRN>"):]
        mint = ("Date,Description,Original Description,Amount,"
                "Transaction Type,Category,Account Name\n" + "".join(
                    f"{d},{s},{s},{a:.2f},debit,Shopping,Main\n"
                    for d, s, a in rows))
        pdf = make_layout_pdf([[
            (740, [(36, "Date"), (120, "Description"), (400, "Amount")]),
            *((720 - 12 * i, [(36, f"{d[5:7]}/{d[8:]}/{d[:4]}"), (120, s),
                              (400, f"-{a:.2f}")])
              for i, (d, s, a) in enumerate(rows))]])
        for name, data in (("north.qif", qif.encode()),
                           ("north.ofx", ofx.encode()),
                           ("north.csv", mint.encode()), ("north.pdf", pdf)):
            with self.subTest(name=name, data=data[:20]):
                self._asked(name, data)
        # and reading a file to compare it writes nothing
        self.assertEqual(self._count(), len(rows))
        for table in ("import_batches", "account_sources"):
            self.assertEqual(self.conn.execute(
                f"SELECT count(*) AS n FROM {table}").fetchone()["n"], 0)

    def test_other_rows_or_another_kind_or_too_few_make_an_account(self):
        self._linked()
        half = _rows(SHOPS[:5]) + [
            (d, f"QUARRY{a:.0f}X", a + 90) for d, _, a in _rows()[:5]]
        for name, data in (
                ("north.csv", _csv(_rows(month=5))),
                ("north.csv", _csv(half)),
                ("visa card.csv", _csv(_rows())),
                ("north.csv", (HEAD + "".join(
                    f"{d},{s},-{a:.2f}\n" for d, s, a in _rows(SHOPS[:4]))
                    ).encode()),
                # the same days and amounts, spent somewhere else
                ("north.csv", _csv([(d, f"QUARRY{i}X", a) for i, (d, _, a)
                                    in enumerate(_rows())]))):
            f = bulk_import.analyze(self.conn, [(name, data)])["files"][0]
            with self.subTest(name=name):
                self.assertTrue(f["new_account_name"], f)
                self.assertNotIn("choices", f)

    def test_an_old_export_grown_by_newer_months_asks(self):
        """Only the days both cover say whether the file is that account's."""
        self._land("lakeside.csv", _csv(_rows()))
        newer = [(d, "NEW " + s, a + m) for m in (4, 5, 6)
                 for d, s, a in _rows(month=m)]
        self._asked("north.csv", _csv(_rows() + newer))
        # and one grown by years, of which only a month is held
        years = [(f"{y}-{1 + i % 12:02d}-{1 + i % 28:02d}", f"SHOP {i}", 5 + i)
                 for y in (2016, 2017, 2018) for i in range(400)]
        self._asked("south.csv", _csv(years + _rows()))

    def test_an_account_with_a_hole_in_its_history_asks(self):
        aid = self._land("lakeside.csv", _csv(_rows()))
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name)"
            " VALUES ('late', %s, '2022-02-02', 7, 'LATE')", (aid,))
        between = [(d, "NEW " + s, a) for m in (6, 7, 8, 9)
                   for d, s, a in _rows(month=m)]
        self._asked("north.csv", _csv(_rows() + between))

    def test_a_few_shared_rows_do_not_ask(self):
        """Two accounts fed the same amount on the same days."""
        self._linked()
        gift = [(f"2020-{m:02d}-05", "GIFT DEPOSIT", 25.0)
                for m in range(1, 9)]
        for i, (d, s, a) in enumerate(gift):
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, name)"
                " VALUES (%s, 'fed', %s, %s, %s)", (f"g{i}", d, a, s))
        # the file holds other rows on the days between
        others = [(f"2020-{m:02d}-{d:02d}", f"SHOP {m}{d}", 3.0 + d)
                  for m in range(1, 9) for d in (9, 20)]
        for extra in (others, others + [
                (f"2019-{m:02d}-11", f"SHOP {m}", 8.0) for m in range(1, 13)]):
            f = bulk_import.analyze(self.conn, [
                ("north.csv", _csv(gift + extra))])["files"][0]
            self.assertEqual(f["new_account_name"], "North", f)
        # the account holds other rows on the days between
        for i, (d, s, a) in enumerate(others * 2):
            self.conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, name)"
                " VALUES (%s, 'fed', %s, %s, %s)", (f"o{i}", d, a, s))
        f = bulk_import.analyze(self.conn, [("north.csv", _csv(gift[:5] + [
            (f"2019-{m:02d}-11", f"SHOP {m}", 8.0) for m in range(1, 13)]
            ))])["files"][0]
        self.assertEqual(f["new_account_name"], "North", f)

    def test_the_new_account_offered_is_never_a_renamed_one(self):
        """An account keeps answering to the name it was made with, so a new
        one offered under that name would be the old one."""
        aid = self._land("harbor.csv", _csv(_rows()))
        self.conn.execute("UPDATE accounts SET display_name = 'Boat'"
                          " WHERE id = %s", (aid,))
        self.conn.execute("DELETE FROM txn_id_keys")
        plan, f = self._asked("harbor.csv", _csv(_rows()))
        self.assertEqual([c["name"] for c in f["choices"]],
                         ["Boat", "Harbor 2 (a new account)"])
        f["account_id"] = f["choices"][-1]["id"]
        got = self._run(plan)
        self.assertTrue(got[0]["ok"], got)
        self.assertNotEqual(got[0]["account_id"], aid)
        self.assertEqual(got[0]["imported"], 11)

    def test_a_file_the_plan_had_no_time_to_read_is_compared_as_it_runs(self):
        """A folder of slow statements is not read whole while the person
        waits; what was left unread is compared before its rows are kept."""
        self._linked()
        old, bulk_import.COMPARE_SECONDS = bulk_import.COMPARE_SECONDS, 0
        self.addCleanup(setattr, bulk_import, "COMPARE_SECONDS", old)
        fresh = _csv(_rows(month=6))
        plan = bulk_import.analyze(self.conn, [
            ("south.csv", fresh), ("north.csv", _csv(_rows()))])
        self.assertEqual([f["new_account_name"] for f in plan["files"]],
                         ["South", "North"])
        got = self._run(plan)
        self.assertEqual([r["ok"] for r in got], [True, False], got)
        self.assertIn("Everyday", got[1]["error"])
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM accounts WHERE name = 'North'").fetchone())
        # sent again on its own it is asked about, and either answer holds
        plan, f = self._asked("north.csv", _csv(_rows()))
        f["account_id"] = f["choices"][-1]["id"]
        self.assertTrue(self._run(plan)[0]["ok"])

    def test_a_large_ledger_costs_little(self):
        self._linked()
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name)"
            " SELECT 'b' || g, 'fed', DATE '2010-01-01' + (g % 4000),"
            "        (g % 9000) / 100.0, 'SHOP ' || g"
            "   FROM generate_series(1, 120000) g")
        rows = [(f"2015-{1 + i % 12:02d}-{1 + i % 28:02d}", f"PLACE {i}",
                 1 + i / 100) for i in range(5000)]
        began = time.monotonic()
        plan = bulk_import.analyze(self.conn, [("north.csv", _csv(rows))])
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(plan["files"][0]["new_account_name"], "North")


if __name__ == "__main__":
    unittest.main()
