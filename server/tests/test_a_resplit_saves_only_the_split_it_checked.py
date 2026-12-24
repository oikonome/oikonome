"""A re-split is checked first (dry run: which lines would lose their
people) and saved second. A person's edit to a line's people that lands
between the two must not be dropped silently by a save that was told
nothing would be lost: the dry run hands back a `check` of the stored
lines, a save that sends it is refused (409) when the lines changed, and a
save from an older client that sends none behaves as before."""

import unittest

from oikonome.engine import people, splits
from oikonome.engine.compat import jsonb

from .test_a_persons_word_on_whose_a_charge_is_is_never_lost import _client
from .util import TODAY, add_txn, make_db

OLD = [{"category": "FOOD_AND_DRINK", "amount": 30},
       {"category": "TRAVEL", "amount": 20}]
NEW = [{"category": "FOOD_AND_DRINK", "amount": 30},
       {"category": "TRAVEL", "amount": 15},
       {"category": "SHOPPING", "amount": 5}]


class AResplitSavesOnlyWhatItChecked(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.kid = people.add(self.conn, "Kid")["id"]
        people.add(self.conn, "Sam")
        self.t = add_txn(self.conn, TODAY, 50.0, "INVENTED STORE",
                         primary="FOOD_AND_DRINK")
        splits.set_split(self.conn, self.t, OLD)
        self.c = _client(self.conn)

    def _dry(self):
        r = self.c.put(f"/api/transactions/{self.t}/split",
                       json={"parts": NEW, "dry_run": True})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _line_people(self, line):
        return self.conn.execute(
            "SELECT people FROM transaction_splits WHERE txn_id = %s "
            "AND line = %s", (self.t, line)).fetchone()["people"]

    def test_a_line_edit_between_check_and_save_refuses_the_save(self):
        dry = self._dry()
        self.assertEqual(dry["drops"], [])
        self.assertIsInstance(dry.get("check"), str)
        # another device sets line 2's people after the check
        self.conn.execute(
            "UPDATE transaction_splits SET people = %s WHERE txn_id = %s "
            "AND line = 2",
            (jsonb([{"member": self.kid, "pct": 100}]), self.t))
        r = self.c.put(f"/api/transactions/{self.t}/split",
                       json={"parts": NEW, "check": dry["check"]})
        self.assertEqual(r.status_code, 409, r.text)
        # the other device's answer is still there, the old split intact
        self.assertIsNotNone(self._line_people(2))
        self.assertEqual(len(splits.for_txn(self.conn, self.t)), 2)

    def test_an_unchanged_split_saves_with_its_check(self):
        dry = self._dry()
        r = self.c.put(f"/api/transactions/{self.t}/split",
                       json={"parts": NEW, "check": dry["check"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(splits.for_txn(self.conn, self.t)), 3)

    def test_an_older_client_without_a_check_saves_as_before(self):
        self._dry()
        self.conn.execute(
            "UPDATE transaction_splits SET people = %s WHERE txn_id = %s "
            "AND line = 2",
            (jsonb([{"member": self.kid, "pct": 100}]), self.t))
        r = self.c.put(f"/api/transactions/{self.t}/split",
                       json={"parts": NEW})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(splits.for_txn(self.conn, self.t)), 3)

    def test_a_first_split_has_a_check_too(self):
        splits.clear_split(self.conn, self.t)
        dry = self._dry()
        r = self.c.put(f"/api/transactions/{self.t}/split",
                       json={"parts": NEW, "check": dry["check"]})
        self.assertEqual(r.status_code, 200, r.text)


if __name__ == "__main__":
    unittest.main()
