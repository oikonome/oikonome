"""A "how many would move" count reads the pay history once.

A door that counts how many charges a change would move decides its rows
in chunks, with the change and without it. Whose pay a deposit is comes
from the household's whole paycheck history, so that reading belongs to
the request, not to a chunk: however many chunks the rows fall into, each
year's pay series is read once. Were it read per chunk, the count's cost
would grow with the square of the ledger.

Every name and figure here is invented.
"""
import datetime as dt
import uuid
from decimal import Decimal
from unittest import mock

from oikonome.engine import attribution, paychecks
from oikonome.web import api_people

from . import test_income_by_person as household

D = dt.date
YEAR = household.YEAR


class TheCountReadsPayHistoryOnce(household._Household):
    def setUp(self):
        super().setUp()
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        self.role("spouse", self.sam)
        self.answer("spouse")

    def reads(self, count, batch):
        """(the count, how often a year's pay series was read) with the
        rows decided `batch` at a time."""
        real = paychecks._year_series
        with mock.patch.object(attribution, "BATCH", batch), \
                mock.patch.object(paychecks, "_year_series",
                                  side_effect=real) as read:
            return count(), read.call_count

    def same_at_any_chunk_size(self, count):
        whole, once = self.reads(count, 500)
        chunked, many = self.reads(count, 2)
        self.assertEqual(chunked, whole)
        self.assertGreater(once, 0, "the count never read the pay series")
        self.assertEqual(many, once)
        return whole

    def test_an_accounts_person(self):
        n = self.same_at_any_chunk_size(
            lambda: api_people._account_would_move(
                self.conn, ["chk"], self.alex))
        self.assertEqual(n, 0)   # answered pay is the spouse's either way

    def test_a_store_rule(self):
        mid = self.conn.execute(
            "INSERT INTO merchants (name, name_source, kind) VALUES "
            "(%s, 'layer1', 'merchant') RETURNING id", (household.PAYROLL,)
        ).fetchone()["id"]
        self.conn.execute("UPDATE transactions SET merchant_id = %s "
                          "WHERE name = %s", (mid, household.PAYROLL))
        self.same_at_any_chunk_size(
            lambda: api_people._would_move(
                self.conn, "merchant", str(mid), ((uuid.UUID(self.alex), Decimal(1)),)))

    def test_a_role_change(self):
        change = {r: (b, b) for r, b in
                  household.people.timelines(self.conn).items()}
        self.same_at_any_chunk_size(
            lambda: api_people._pay_moved(self.conn, change))

    def test_the_counter_every_door_shares(self):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE removed = 0")]
        self.same_at_any_chunk_size(
            lambda: attribution.count_moved(
                self.conn, ids, before={"defaults": {"chk": None}},
                after={"defaults": {"chk": self.alex}}))
