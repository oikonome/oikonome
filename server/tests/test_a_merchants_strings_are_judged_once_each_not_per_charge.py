"""Whether a bank string is another merchant's is asked once per string.

A merchant has a handful of strings and thousands of charges. Asked per
charge, the lookup made every page that names a merchant's scope (the bulk
category preview, a rename) take longer than a browser waits on a ledger of
a few years. The database's own count of the lookups is what is held here,
not a time.
"""

import datetime as dt
import json
import unittest
from unittest import mock

from oikonome.engine import merchant_dedup, merchant_identity

from .util import TODAY, add_txn, make_db, write_config

CHARGES = 240


def _lookups(plan) -> int:
    """How often the plan went to the alias map for one string's owner."""
    n = plan["Actual Loops"] if plan.get("Alias") == "ka" else 0
    return n + sum(_lookups(p) for p in plan.get("Plans", ()))


class StringsJudgedOnceTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        with self.conn.transaction():
            for i in range(CHARGES):
                add_txn(self.conn, TODAY - dt.timedelta(days=i % 300),
                        5.0 + i, "COPPERLINE BIKES", merchant="Copperline")
                add_txn(self.conn, TODAY - dt.timedelta(days=i % 300),
                        9.0 + i, "FERN TEA", merchant="Fern Tea")
        merchant_dedup.apply(self.conn)

    def _count(self, call) -> int:
        seen = []
        real = self.conn.execute

        def spy(sql, params=None, *a, **kw):
            if "merchant_canonical ka" in str(sql):
                r = real("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params)
                doc = next(iter(r.fetchone().values()))
                doc = json.loads(doc) if isinstance(doc, str) else doc
                seen.append(_lookups(doc[0]["Plan"]))
            return real(sql, params, *a, **kw) if params is not None \
                else real(sql, *a, **kw)

        with mock.patch.object(self.conn, "execute", side_effect=spy):
            out = call()
        self.assertTrue(seen, "the check was not asked at all")
        self.assertTrue(out)
        return max(seen)

    def test_the_strings_of_a_name(self):
        self.assertLessEqual(self._count(
            lambda: merchant_dedup.raw_strings_for(self.conn, "Copperline")),
            4)

    def test_the_rule_holders_of_moved_strings(self):
        mid = self.conn.execute(
            "SELECT id::text AS id FROM merchants WHERE name = 'Copperline'"
        ).fetchone()["id"]
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('merchant', %s, '[]')", (mid,))
        self.assertLessEqual(self._count(
            lambda: merchant_identity._rule_holders(
                self.conn, ["Copperline"])), 4)


if __name__ == "__main__":
    unittest.main()
