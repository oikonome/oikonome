"""The year-end package is re-footed by an accountant: the rows of
ledger.csv under a Schedule C line, summed by "Counted as cost", are that
line of profit-and-loss.csv. A refund with no line of its own counts on
the line of the cost it reverses, so its ledger row has to name that line
too; and a cost that has no line reads as unlined in both, whatever its
category is called."""
import collections
import csv
import datetime as dt
import io
import os
import unittest
import uuid
import zipfile

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import books, entities

from .util import _ensure_db, add_txn, seed_accounts, write_config

SUFFIX = " (includes principal)"


class LedgerAddsUpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.appmod = appmod

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.client = TestClient(self.appmod.app)
        r = self.client.post("/api/signup", data={
            "email": f"lau-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        tid = self.client.get("/api/me").json()["tenant_id"]
        self.conn = tenancy.tenant_connect(tid)
        seed_accounts(self.conn)
        write_config(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,balance_current)"
            " VALUES ('biz','it1','Biz Checking','depository','checking',1000)")
        self.eid = entities.create_entity(
            self.conn, name="Example Works LLC", structure="sole_prop",
            business_start_date="2023-01-01")["id"]
        entities.assign_account(self.conn, "biz", self.eid)

    def tearDown(self):
        self.conn.close()

    def _txn(self, day, amount, name, line=None,
             primary="GENERAL_MERCHANDISE"):
        tid = add_txn(self.conn, day, amount, name, account="biz",
                      primary=primary)
        if line:
            books.classify(self.conn, tid, "operating", sched_c_line=line)
        return tid

    def _package(self, year):
        r = self.client.get(
            f"/api/business/entities/{self.eid}/package.zip?year={year}")
        self.assertEqual(r.status_code, 200, r.text)
        z = zipfile.ZipFile(io.BytesIO(r.content))

        def rows(name):
            return list(csv.reader(io.StringIO(z.read(name).decode())))
        pnl = rows("profit-and-loss.csv")
        at = pnl.index(["Schedule C line", "Amount"])
        lines = {}
        for r in pnl[at + 1:]:
            if not r or not r[0]:
                break
            lines[r[0]] = float(r[1])
        led = rows("ledger.csv")
        head = {h: i for i, h in enumerate(led[0])}
        got = collections.Counter()
        for r in led[1:]:
            cost = r[head["Counted as cost"]]
            if cost and r[head["Bucket"]] == "operating":
                got[r[head["Schedule C line"]].removesuffix(SUFFIX)] += \
                    float(cost)
        return lines, {k: round(v, 2) for k, v in got.items()
                       if abs(v) >= 0.005}

    def _adds_up(self, year, want):
        lines, ledger = self._package(year)
        self.assertEqual(lines, want)
        self.assertEqual(ledger, lines)

    def test_a_refund_is_on_the_line_of_the_cost_it_reverses(self):
        self._txn(dt.date(2024, 3, 4), 310.0, "HARBOR SUPPLY", "Supplies")
        self._txn(dt.date(2024, 3, 19), -75.0, "HARBOR SUPPLY")
        self._adds_up(2024, {"Supplies": 235.0})

    def test_a_refund_of_last_years_cost_names_its_line(self):
        self._txn(dt.date(2023, 12, 12), 310.0, "HARBOR SUPPLY", "Supplies")
        self._txn(dt.date(2024, 1, 8), -75.0, "HARBOR SUPPLY")
        self._adds_up(2024, {"Supplies": -75.0})

    def test_a_refund_given_a_bucket_and_no_line_agrees(self):
        self._txn(dt.date(2024, 3, 4), 310.0, "HARBOR SUPPLY", "Supplies")
        back = self._txn(dt.date(2024, 3, 19), -75.0, "HARBOR SUPPLY")
        books.classify(self.conn, back, "operating")
        self._adds_up(2024, {"Supplies": 235.0})

    def test_a_category_that_reads_like_a_line_is_not_one(self):
        self._txn(dt.date(2024, 5, 6), 42.0, "HARBOR SUPPLY",
                  primary="Supplies")
        self._adds_up(2024, {books.UNLINED: 42.0})

    def test_the_years_lines_add_up_to_all_the_years(self):
        self._txn(dt.date(2023, 2, 2), -20.0, "HARBOR SUPPLY")
        self._txn(dt.date(2024, 3, 4), 310.0, "HARBOR SUPPLY", "Supplies")
        self._txn(dt.date(2024, 3, 19), -75.0, "HARBOR SUPPLY")
        total = collections.Counter()
        for y in (2023, 2024):
            total.update(books.pnl(self.conn, self.eid, y)
                         ["operating_by_line"])
        self.assertEqual(
            books.pnl(self.conn, self.eid)["operating_by_line"], dict(total))


if __name__ == "__main__":
    unittest.main()
