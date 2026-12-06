"""Whose a bill is, said from the bill (specs/person-attribution.md,
"Bills"): a bill names no one, its payments follow their store's rule like
any charge there, so the Bills list carries each bill's stores with their
store rule's answer, and the bill's edit form saves that answer through
the store rules door. Every name and amount here is invented.
"""

import datetime as dt
import unittest
import unittest.mock

from oikonome.engine import people
from oikonome.engine.compat import jsonb

from .test_whose_each_charge_is import _client, _merchant, _person, _pin_today
from .util import TODAY, add_bill, add_txn, make_db, write_config


class WhoseBillIsThis(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = str(_person(c, "Alex"))
        self.sam = str(_person(c, "Sam"))
        self.c = _client(c)
        _pin_today(self)
        m = TODAY.replace(day=1)
        self.phone = str(_merchant(c, "Phone Co"))
        add_bill(c, "Phone Co", 70.0, next_due=m.replace(day=5).isoformat())
        self._stores("Phone Co", [(self.phone, "Phone Co")])
        self.paid = add_txn(c, m.replace(day=5), 70.0, "PHONE CO",
                            primary="RENT_AND_UTILITIES")
        last = add_txn(c, m - dt.timedelta(days=26), 70.0, "PHONE CO",
                       primary="RENT_AND_UTILITIES")
        c.execute("UPDATE transactions SET merchant_id = %s "
                  "WHERE id = ANY(%s)", (self.phone, [self.paid, last]))

    def _stores(self, payee, refs):
        self.conn.execute(
            "UPDATE bills SET raw = (raw - 'merchant_names' - "
            "'merchant_offered') || %s WHERE payee = %s",
            (jsonb({"merchant_refs": [{"id": i, "name": n} for i, n in refs],
                    "merchant_pinned": bool(refs)}), payee))

    def _bill(self, payee="Phone Co", **params):
        r = self.c.get("/api/bills", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return next(b for b in r.json()["bills"] if b["payee"] == payee)

    def _rule(self, member, **extra):
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": self.phone, "member": member, **extra})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_bills_list_names_each_bills_stores_and_their_answers(self):
        b = self._bill()
        self.assertEqual((b["person"], b["person_state"]), (None, "unset"))
        self.assertEqual(len(b["person_stores"]), 1)
        store = b["person_stores"][0]
        self.assertEqual((store["merchant_id"], store["name"],
                          store["answer"], store["rule"]),
                         (self.phone, "Phone Co", None, None))
        self._rule(self.sam, new=True)
        b = self._bill()
        self.assertEqual((b["person"], b["person_state"]),
                         (self.sam, "person"))
        self.assertEqual(b["person_stores"][0]["answer"], self.sam)
        self.assertTrue(b["person_stores"][0]["rule"]["version"])

    def test_naming_the_bills_store_puts_the_bill_under_that_person(self):
        dry = self._rule(self.sam, new=True, dry_run=True)
        # both payments at the store move, counted before the save
        self.assertEqual((dry["saved"], dry["would_move"]), (False, 2))
        self.assertEqual(self._rule(self.sam, new=True)["would_move"], 2)
        r = self.c.get("/api/bills", params={"person": self.sam})
        self.assertEqual(r.status_code, 200, r.text)
        mine = {b["payee"]: b["person_part"] for b in r.json()["bills"]}
        self.assertEqual(mine, {"Phone Co": 70.0})
        r = self.c.get("/api/bills", params={"person": self.alex})
        self.assertEqual(r.json()["bills"], [])

    def test_shared_on_purpose_is_an_answer(self):
        self._rule("shared", new=True)
        b = self._bill()
        self.assertEqual((b["person"], b["person_stores"][0]["answer"]),
                         ("shared", "shared"))

    def test_clearing_takes_the_store_rule_away_and_is_counted_first(self):
        rule = self._rule(self.sam, new=True)["rule"]
        # a dry run of the rule switched off counts what the removal moves
        dry = self._rule(self.sam, enabled=False, dry_run=True,
                         version=rule["version"])
        self.assertEqual(dry["would_move"], 2)
        r = self.c.delete(f"/api/people/rules/{rule['id']}",
                          params={"version": rule["version"]})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill()
        self.assertEqual((b["person"], b["person_stores"][0]["answer"]),
                         (None, None))

    def test_stores_that_disagree_give_the_bill_no_one_answer(self):
        other = str(_merchant(self.conn, "Phone Co Store"))
        self._stores("Phone Co", [(self.phone, "Phone Co"),
                                  (other, "Phone Co Store")])
        self._rule(self.sam, new=True)
        b = self._bill()
        # one store Sam's, one with no rule: not "not set", which would
        # read as taking Sam's away
        self.assertEqual((b["person"], b["person_state"]), (None, "mixed"))
        self.assertEqual({s["merchant_id"]: s["answer"]
                          for s in b["person_stores"]},
                         {self.phone: self.sam, other: None})

    def test_a_paused_store_rule_reads_as_mixed_and_a_split_as_itself(self):
        rule = self._rule(self.sam, new=True)["rule"]
        self.c.post(f"/api/people/rules/{rule['id']}/enabled",
                    json={"enabled": False, "version": rule["version"]})
        b = self._bill()
        self.assertEqual((b["person"], b["person_state"]), (None, "mixed"))
        self.assertFalse(b["person_stores"][0]["rule"]["enabled"])
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": self.phone,
            "version": b["person_stores"][0]["rule"]["version"],
            "people": [{"member": self.sam, "pct": 50},
                       {"member": self.alex, "pct": 50}]})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill()
        # the one store's split, switched on by the edit: no one person;
        # the bill carries the split beside "mixed"
        self.assertEqual((b["person"], b["person_state"]), (None, "mixed"))
        self.assertEqual([p["pct"] for p in b["person_split"]], [50.0, 50.0])

    def test_income_carries_no_bill_person(self):
        add_bill(self.conn, "Northwind Payroll", 2000.0, income=True,
                 next_due=TODAY.replace(day=10).isoformat())
        b = self._bill("Northwind Payroll")
        self.assertNotIn("person_stores", b)

    def test_naming_bills_costs_the_same_statements_for_many_bills(self):
        from oikonome.web.api_people import bill_stores

        def statements(n):
            for i in range(n):
                payee = f"Invented Utility {n}-{i}"
                m = str(_merchant(self.conn, payee))
                add_bill(self.conn, payee, 20.0 + i,
                         next_due=TODAY.replace(day=20).isoformat())
                self._stores(payee, [(m, payee)])
                self.conn.execute(
                    "INSERT INTO person_rules (kind, key, shares) VALUES "
                    "('merchant', %s, %s)",
                    (m, jsonb([{"member": self.sam, "pct": 100}])))
            rows = self.conn.execute(
                "SELECT payee, amount, raw FROM bills WHERE active = 1 "
                "AND payee LIKE %s", (f"Invented Utility {n}-%",)).fetchall()
            seen = []
            real = self.conn.execute

            def spy(*a, **k):
                seen.append(a[0])
                return real(*a, **k)
            with unittest.mock.patch.object(self.conn, "execute", spy):
                got = bill_stores(self.conn, rows)
            self.assertEqual(len(got), n)
            self.assertTrue(all(v["person"] == self.sam
                                for v in got.values()))
            return len(seen)
        self.assertEqual(statements(2), statements(12))

    def test_a_bill_matched_by_its_words_has_no_store_to_name(self):
        add_bill(self.conn, "Zenith Water", 33.0,
                 next_due=TODAY.replace(day=28).isoformat())
        self.conn.execute(
            "UPDATE bills SET raw = raw - 'merchant_refs' - 'merchant_names'"
            " - 'merchant_pinned' - 'merchant_offered' "
            "WHERE payee = 'Zenith Water'")
        b = self._bill("Zenith Water")
        self.assertEqual(b["person_stores"], [])
        self.assertIsNone(b["person"])

    def test_below_two_people_the_bill_says_nothing_of_people(self):
        people.archive(self.conn, self.alex)
        b = self._bill()
        self.assertNotIn("person_stores", b)
        self.assertNotIn("person", b)


if __name__ == "__main__":
    unittest.main()
