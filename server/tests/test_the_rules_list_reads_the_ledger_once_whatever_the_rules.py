"""The list of person rules says which rules reach no live charge, and
its cost does not grow with the number of rules.

A merchant rule reaches nothing when its merchant holds no live charge; a
category rule when no live charge or split line carries its category. The
answer is read in one statement whose two kinds are each an anti-join —
never a scan of the ledger for each rule — and the stores' names are read
together. The check for one rule names that rule alone.

Every name and figure here is invented.
"""

import unittest
import uuid
from unittest import mock

from oikonome.engine import people
from oikonome.web import api_people

from .test_a_persons_word_on_whose_a_charge_is_is_never_lost import (
    _client, _merchant)
from .util import TODAY, add_txn, make_db

# The answer stated row by row, as the list first read it: each rule
# against the whole ledger. The faster statement must name the same rules.
ROW_BY_ROW = """
SELECT r.id FROM person_rules r
 WHERE (r.kind = 'merchant' AND NOT EXISTS (
            SELECT 1 FROM transactions t
             WHERE t.removed = 0 AND t.merchant_id::text = r.key))
    OR (r.kind = 'category' AND NOT EXISTS (
            SELECT 1 FROM transactions t
              LEFT JOIN transaction_splits sp ON sp.txn_id = t.id
             WHERE t.removed = 0 AND btrim(regexp_replace(replace(
                   COALESCE(sp.category, t.category_override,
                            t.category_primary), '_', ' '), '\\s+', ' ', 'g'))
                   = r.key))"""


class _Counting:
    def __init__(self, conn):
        self._conn = conn
        self.statements = []

    def execute(self, sql, *a, **kw):
        self.statements.append(str(sql))
        return self._conn.execute(sql, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class TheRulesListReadsTheLedgerOnce(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.sam = people.add(self.conn, "Sam")["id"]
        people.add(self.conn, "Alex")
        self.c = _client(self.conn)
        self._n = 0

    def _rule(self, kind, key):
        return self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) VALUES "
            "(%s, %s, %s::jsonb) RETURNING id",
            (kind, key, f'[{{"member": "{self.sam}", "pct": 100}}]')
        ).fetchone()["id"]

    def _charge(self, merchant=None, *, primary="GENERAL_MERCHANDISE",
                override=None, removed=False, split=None):
        self._n += 1
        t = add_txn(self.conn, TODAY, 12.0, f"INVENTED {self._n}",
                    primary=primary, override=override,
                    txn_id=f"rl{self._n}")
        self.conn.execute(
            "UPDATE transactions SET merchant_id = %s, removed = %s "
            "WHERE id = %s", (merchant, 1 if removed else 0, t))
        for i, cat in enumerate(split or (), 1):
            self.conn.execute(
                "INSERT INTO transaction_splits (txn_id, line, category, "
                "amount) VALUES (%s, %s, %s, 6.0)", (t, i, cat))
        return t

    def _household(self) -> dict:
        """Rules of every kind and reach: {name: rule id}."""
        live = _merchant(self.conn, "Invented Grocer")
        withdrawn = _merchant(self.conn, "Invented Florist")
        empty = _merchant(self.conn, "Invented Kiosk")
        self._charge(live)
        self._charge(live)
        self._charge(withdrawn, removed=True)
        self._charge(primary="FOOD_AND_DRINK")
        self._charge(override="Pet  care")
        self._charge(primary="TRAVEL", split=["HOME_IMPROVEMENT", "Gifts"])
        self._charge(primary="ENTERTAINMENT", removed=True)
        return {
            "store live": self._rule("merchant", str(live)),
            "store withdrawn": self._rule("merchant", str(withdrawn)),
            "store empty": self._rule("merchant", str(empty)),
            "store unlisted": self._rule("merchant", str(uuid.uuid4())),
            "store upper": self._rule("merchant", str(live).upper()),
            "store odd key": self._rule("merchant", "not an id"),
            "cat primary": self._rule("category", "FOOD AND DRINK"),
            "cat override": self._rule("category", "Pet care"),
            "cat line": self._rule("category", "HOME IMPROVEMENT"),
            "cat line as typed": self._rule("category", "Gifts"),
            "cat under a split": self._rule("category", "TRAVEL"),
            "cat withdrawn": self._rule("category", "ENTERTAINMENT"),
            "cat unused": self._rule("category", "Stationery"),
            "payer": self._rule("payer", "invented payroll"),
        }

    def _dead(self, sql=None):
        return {r["id"] for r in self.conn.execute(
            sql or api_people._REACHES_NOTHING)}

    def test_the_same_rules_reach_nothing_as_when_read_row_by_row(self):
        ids = self._household()
        dead = self._dead()
        self.assertEqual(dead, self._dead(ROW_BY_ROW))
        self.assertEqual(
            {n for n, i in ids.items() if i in dead},
            {"store withdrawn", "store empty", "store unlisted",
             "store upper", "store odd key", "cat under a split",
             "cat withdrawn", "cat unused"})

    def test_the_list_says_the_same_for_every_rule(self):
        ids = self._household()
        dead = self._dead(ROW_BY_ROW)
        rules = self.c.get("/api/people/rules").json()["rules"]
        self.assertEqual({r["id"]: r["matches_nothing"] for r in rules},
                         {str(i): i in dead for n, i in ids.items()
                          if n != "payer"})
        label = {r["id"]: r["label"] for r in rules}
        self.assertEqual(label[str(ids["store live"])], "Invented Grocer")
        self.assertEqual(label[str(ids["store empty"])], "Invented Kiosk")
        for gone in ("store unlisted", "store upper", "store odd key"):
            self.assertEqual(label[str(ids[gone])],
                             "a merchant no longer listed")
        self.assertEqual(label[str(ids["cat override"])], "Pet care")

    def test_neither_kind_scans_the_ledger_for_each_rule(self):
        self._household()
        plan = "\n".join(r["QUERY PLAN"] for r in self.conn.execute(
            "EXPLAIN " + api_people._REACHES_NOTHING))
        self.assertNotIn("SubPlan", plan)
        self.assertEqual(plan.count("Anti Join"), 2, plan)
        # the row-by-row form is the one that plans a scan per rule
        old = "\n".join(r["QUERY PLAN"] for r in self.conn.execute(
            "EXPLAIN " + ROW_BY_ROW))
        self.assertIn("SubPlan", old)

    def _statements(self):
        seen = []
        connect = api_people._conn

        def counted(user):
            seen.append(_Counting(connect(user)))
            return seen[-1]
        with mock.patch.object(api_people, "_conn", counted):
            got = self.c.get("/api/people/rules")
        self.assertEqual(got.status_code, 200, got.text)
        return seen[-1].statements

    def test_the_list_runs_as_many_statements_for_forty_stores_as_for_two(
            self):
        for name in ("Invented Grocer", "Invented Kiosk"):
            self._rule("merchant", str(_merchant(self.conn, name)))
        few = self._statements()
        for i in range(38):
            self._rule("merchant",
                       str(_merchant(self.conn, f"Invented Stall {i}")))
        many = self._statements()
        self.assertEqual(len(self.c.get("/api/people/rules").json()["rules"]),
                         40)
        self.assertEqual(len(many), len(few), many)
        self.assertEqual(
            sum(1 for s in many if "FROM merchants" in s), 1, many)

    def test_the_check_for_one_rule_names_that_rule_alone(self):
        ids = self._household()
        conn = _Counting(self.conn)
        for name in ("store empty", "cat unused", "store live"):
            out = api_people._rule_one(conn, ids[name])
            self.assertEqual(out["matches_nothing"], name != "store live")
        asked = [s for s in conn.statements if "NOT EXISTS" in s]
        self.assertEqual(len(asked), 3)
        # the statement itself names no rule but the one asked about
        for name in ("store empty", "cat unused", "store live"):
            got = {r["id"] for r in self.conn.execute(
                asked[0], (ids[name],))}
            self.assertEqual(got, {ids[name]} - {ids["store live"]})

if __name__ == "__main__":
    unittest.main()
