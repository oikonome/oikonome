"""A ledger read in slices names each row's people exactly as the page
does, and reads what decides them once.

The download door reads, decorates and writes its rows a slice at a time.
Whose a deposit is comes from the household's paycheck history, the rules
and each account's person; those are read once for the whole download,
however many slices it takes, and every row carries the same `people` it
would if each slice were decided on its own.

Every name and figure here is invented.
"""
import datetime as dt
import json
from unittest import mock

from oikonome.web import api_ledger

from .test_income_by_person import YEAR, _Household
from .util import add_txn

D = dt.date
# the read of the bank accounts' deposits the paycheck history is built on
HISTORY_READ = "feed_set_aside"


class _Counting:
    def __init__(self, conn):
        self._conn, self.statements = conn, []

    def execute(self, sql, *a, **kw):
        self.statements.append(str(sql))
        return self._conn.execute(sql, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _each_slice_on_its_own(conn):
    return lambda out: api_ledger._stamp_people(conn, out)


class ADownloadInSlices(_Household):
    def setUp(self):
        super().setUp()
        self.biweekly(D(YEAR - 1, 1, 9), D(YEAR - 1, 12, 31), 1500.0)
        self.biweekly(D(YEAR, 1, 8), D(YEAR, 6, 30), 1600.0)
        for i in range(12):
            add_txn(self.conn, D(YEAR - 1, 2, 3) + dt.timedelta(days=37 * i),
                    20.0 + i, "INVENTED GROCER", txn_id=f"shop{i}")
        add_txn(self.conn, D(YEAR, 3, 31), -200.0, "Contoso Bank interest",
                account="chk", primary="INCOME",
                detailed="INCOME_INTEREST_EARNED", txn_id="int1")
        self.account_is(self.alex)
        self.role("primary", self.sam)
        self.answer("primary", year=YEAR - 1)
        self.answer("primary", year=YEAR)
        self.rule("INVENTED GROCER", self.sam)

    def rows(self, chunk, conn=None):
        payload = api_ledger._transactions_payload(
            conn or self.conn, date_from=f"{YEAR - 1}-01-01",
            date_to=f"{YEAR}-12-31", per_page=10_000, chunk=chunk)
        return [r for part in payload["rows"] for r in part]

    def test_every_row_reads_as_it_does_decided_slice_by_slice(self):
        together = self.rows(5)
        with mock.patch.object(api_ledger, "_people_stamper",
                               _each_slice_on_its_own):
            apart = self.rows(5)
        self.assertGreater(len(together), 50)
        self.assertEqual(json.dumps(together, default=str),
                         json.dumps(apart, default=str))
        said = {r["id"]: r["people"]["source"] for r in together}
        self.assertEqual(said[self.on(D(YEAR - 1, 1, 9))], "pay_primary")
        self.assertEqual(said[self.on(D(YEAR, 1, 8))], "pay_primary")
        self.assertEqual(said["shop0"], "merchant")
        # one slice or many, the same rows with the same people
        self.assertEqual(json.dumps(self.rows(10_000), default=str),
                         json.dumps(together, default=str))

    def test_the_paycheck_history_is_read_once_however_many_slices(self):
        def reads(chunk):
            conn = _Counting(self.conn)
            n = len(self.rows(chunk, conn))
            return n, conn.statements
        n, one = reads(10_000)
        _n, many = reads(5)
        self.assertGreaterEqual(n // 5, 10)

        def count(statements, mark):
            return sum(1 for s in statements if mark in s)
        self.assertGreater(count(one, HISTORY_READ), 0)
        self.assertEqual(count(many, HISTORY_READ), count(one, HISTORY_READ))
        # the rules in force: read once, with the one context
        rules = "FROM person_rules WHERE enabled"
        self.assertEqual((count(one, rules), count(many, rules)), (1, 1))

    def test_a_household_of_one_stamps_no_people_on_any_slice(self):
        self.conn.execute("UPDATE household_members SET archived_at = now() "
                          "WHERE id = %s", (self.sam,))
        self.assertTrue(all("people" not in r for r in self.rows(5)))
