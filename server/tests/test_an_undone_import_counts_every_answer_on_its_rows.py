"""Everything a person can hang on a charge is counted before an import is
undone, and keeps the row when a file's rows are replaced.

Undoing an import deletes its rows for good and what hangs off them goes
too, so the prompt counts it, and the door that replaces an earlier file's
rows keeps any row a person has said something about. Both lists are read
here against the one list of tables that follow a charge
(reanchor.CHILD_TABLES), so a table added there is counted here too. The
store matchers' tables are the machine's and count for nothing."""

import datetime as dt
import inspect
import re
import unittest

from oikonome.engine.compat import jsonb
from oikonome.sync import batches, reanchor

from .util import add_txn, make_db

MACHINE_WRITTEN = {"amazon_matches", "costco_matches"}


class EveryAnswerCounts(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def test_both_lists_name_every_table_that_follows_a_charge(self):
        want = {t for t, _c in reanchor.CHILD_TABLES} - MACHINE_WRITTEN
        for fn in (batches.annotated, batches.recent):
            read = set(re.findall(r"FROM (\w+) \w+\s", inspect.getsource(fn)))
            self.assertEqual(want - read, set(), fn.__name__)

    def test_an_answered_payee_keeps_the_row_and_is_counted(self):
        bid = batches.create(self.conn, "csv", "chk", "statement.csv")
        ids = [add_txn(self.conn, dt.date(2026, 3, d), 17.0, "INVENTED SHOP",
                       account="chk", txn_id=f"csv:answered{d}")
               for d in (4, 5)]
        self.conn.execute("UPDATE transactions SET raw = %s"
                          " WHERE id = ANY(%s)",
                          (jsonb({"_batches": [bid], "_batch": bid}), ids))
        self.conn.execute(
            "INSERT INTO payee_answers (txn_id, verdict, payee_key, rule)"
            " VALUES (%s, 'bank', 'invented payee', 'repeat')", (ids[0],))
        self.assertEqual(batches.annotated(self.conn, ids), {ids[0]})
        got = {b["id"]: b for b in batches.recent(self.conn)}[bid]
        self.assertEqual((got["row_count"], got["annotations"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
