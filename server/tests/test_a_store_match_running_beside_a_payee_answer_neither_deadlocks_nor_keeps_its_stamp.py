"""The answer door and the store matcher share no lock. A matcher run
that read its rows before the pin looks again before it writes, and
leaves the charge alone: no stamp, no split, no order record. A matcher
that wrote first is undone by the pin and by the next run. And the two
never wait on each other in a cycle: the answer takes the identity lock and
its own row, the matcher never takes the identity lock
(specs/payee-answers.md).
"""
import dataclasses
import re
import threading
import unittest
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import payee_check, store_match
from oikonome.engine.compat import as_date, jsonb

from .payee_fixtures import MAILER, Shop
from .util import make_db

STORE = dataclasses.replace(store_match.AMAZON,
                            name_re=re.compile(r"fabrikam", re.IGNORECASE))
ITEMS = [{"category": "Household", "amount": 10},
         {"category": "Garden", "amount": 6.75}]


class MatcherBesideAnAnswerTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled(day="2026-11-16", amount=16.75)
        self.conn.execute(
            """INSERT INTO amazon_orders (dedup_key, account, date, amount,
                   payee, category, is_refund, items_json)
               VALUES ('o1', 'acct', %s, -16.75, 'Fabrikam', 'Household', 0,
                       %s)""", (as_date("2026-11-15"), jsonb(ITEMS)))
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]

    def _store_marks(self):
        row = self.s.cells(self.t)
        parts = self.conn.execute(
            "SELECT count(*) AS n FROM transaction_splits WHERE txn_id = %s",
            (self.t,)).fetchone()["n"]
        held = self.conn.execute(
            "SELECT count(*) AS n FROM amazon_matches"
            " WHERE transaction_id = %s", (self.t,)).fetchone()["n"]
        return row["source"], parts, held

    def _match_with_a_pin_after_the_read(self, seam="record_parts"):
        """Run the matcher; the answer lands on its own connection once
        the matcher has read its rows and before it writes."""
        real = getattr(store_match, seam)
        answered = []

        def pin_then(*a, **kw):
            if not answered:
                other = tenancy.tenant_connect(self.tid)
                try:
                    Shop(other).answer(self.t, "other")
                    answered.append(payee_check.apply(other,
                                                      txn_ids=[self.t]))
                finally:
                    other.close()
            return real(*a, **kw)

        with mock.patch.object(store_match, seam, pin_then):
            out = store_match.run_match(self.conn, STORE)
        self.assertEqual(answered[0]["pinned"], 1)
        self.assertEqual(self.s.merchant(self.t), MAILER)
        return out

    def test_a_matcher_that_read_before_the_pin_leaves_the_charge_alone(self):
        out = self._match_with_a_pin_after_the_read()
        self.assertEqual(self._store_marks(), (None, 0, 0))
        self.assertEqual((out["matched"], out["split"]), (0, 0))
        store_match.run_match(self.conn, STORE)
        self.assertEqual(self._store_marks(), (None, 0, 0))
        self.assertEqual(self.s.merchant(self.t), MAILER)

    def test_a_charge_pinned_after_the_read_is_not_marked_unmatched(self):
        self.conn.execute("DELETE FROM amazon_orders")
        self._match_with_a_pin_after_the_read("_usable")
        self.assertEqual(self._store_marks(), (None, 0, 0))

    def test_an_order_paid_in_two_charges_lets_go_of_both(self):
        rest = self.s.fabrikam("rest", "2026-11-17", 5.25)
        self.conn.execute("UPDATE amazon_orders SET amount = -22")
        two = dataclasses.replace(STORE, split_window=14,
                                  split_records=("account", "acct"))
        with mock.patch(f"{__name__}.STORE", two):
            store_match.run_match(self.conn, STORE)
            self.assertEqual(self._store_marks()[2], 1)
            self._match_with_a_pin_after_the_read()
        self.assertEqual(self._store_marks(), (None, 0, 0))
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM amazon_matches").fetchone()["n"], 0)
        self.assertEqual(self.s.cells(rest)["override"],
                         f"{STORE.label} - Unmatched")

    def test_the_two_at_once_finish_and_the_stamp_does_not_stay(self):
        errors = []

        def matcher():
            other = tenancy.tenant_connect(self.tid)
            try:
                for _ in range(5):
                    store_match.run_match(other, STORE)
            except Exception as e:                       # noqa: BLE001
                errors.append(repr(e))
            finally:
                other.close()

        th = threading.Thread(target=matcher)
        th.start()
        try:
            for _ in range(5):
                self.s.answer(self.t, "other")
                payee_check.apply(self.conn, txn_ids=[self.t])
                self.s.answer(self.t, "bank")
                payee_check.apply(self.conn, txn_ids=[self.t])
            self.s.answer(self.t, "other")
            payee_check.apply(self.conn, txn_ids=[self.t])
        finally:
            th.join(60)
        self.assertFalse(th.is_alive())
        self.assertEqual(errors, [])
        store_match.run_match(self.conn, STORE)
        self.assertEqual(self._store_marks(), (None, 0, 0))
        self.assertEqual(self.s.merchant(self.t), MAILER)


if __name__ == "__main__":
    unittest.main()
