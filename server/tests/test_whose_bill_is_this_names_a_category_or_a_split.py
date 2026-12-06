"""Whose a bill is, for a bill with no store and for a bill two people
share by percent (specs/person-attribution.md, "Bills"). An envelope that
counts every charge of its category pays no store, so its form names the
category instead: the Bills list carries the stored categories the pool
counts with their category rule's answer, saved through the same rules
door. A split is a rule's own shares, and a bill whose rules all say one
split reads as that split, never as "mixed". Every name and amount here
is invented.
"""

import unittest
import unittest.mock

from oikonome.engine import attribution
from oikonome.engine.compat import jsonb

from .test_whose_each_charge_is import _client, _merchant, _person, _pin_today
from .util import TODAY, add_bill, add_txn, make_db, write_config


class BillPersonBase(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.avery = str(_person(c, "Avery"))
        self.blake = str(_person(c, "Blake"))
        self.c = _client(c)
        _pin_today(self)
        self.m = TODAY.replace(day=1)

    def _bill(self, payee, **params):
        r = self.c.get("/api/bills", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return next(b for b in r.json()["bills"] if b["payee"] == payee)

    def _set(self, kind, key, **body):
        r = self.c.post("/api/people/rules", json={
            "kind": kind, "key": key, **body})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _who(self, txn_id):
        a = attribution.shares_for(self.conn, [txn_id])[(txn_id, 0)]
        return a.source, sorted((str(m) if m else None, float(f))
                                for m, f in a.parts)


class AnEnvelopeWithNoStoreIsOnePersons(BillPersonBase):
    """An envelope matched only by its category has no store to name; the
    bill's person pick saves a category rule."""

    def setUp(self):
        super().setUp()
        c = self.conn
        add_bill(c, "Lessons", 260.0, bill_type="envelope", category="Lessons",
                 match_category=True)
        c.execute("UPDATE bills SET raw = raw - 'merchant_refs' - "
                  "'merchant_names' - 'merchant_pinned' - 'merchant_offered'"
                  " WHERE payee = 'Lessons'")
        self.paid = [add_txn(c, self.m.replace(day=d), amt, name,
                             primary="GENERAL_MERCHANDISE", override="Lessons")
                     for d, amt, name in ((3, 80.0, "CASH WITHDRAWAL"),
                                          (9, 95.0, "PAYMENT APP 4417"))]

    def test_an_envelope_with_no_store_is_given_to_one_person(self):
        b = self._bill("Lessons")
        self.assertEqual(b["person_stores"], [])
        self.assertEqual((b["person"], b["person_state"]), (None, "unset"))
        self.assertEqual([(k["category"], k["answer"], k["rule"])
                          for k in b["person_categories"]],
                         [("Lessons", None, None)])
        # counted by the rules door's dry run, then saved by it
        dry = self._set("category", "Lessons", member=self.avery, new=True,
                        dry_run=True)
        self.assertEqual((dry["saved"], dry["would_move"]), (False, 2))
        self.assertEqual(self._set("category", "Lessons", member=self.avery,
                                   new=True)["would_move"], 2)
        b = self._bill("Lessons")
        self.assertEqual((b["person"], b["person_state"]),
                         (self.avery, "person"))
        cat = b["person_categories"][0]
        self.assertEqual(cat["answer"], self.avery)
        self.assertTrue(cat["rule"]["version"])
        for t in self.paid:
            self.assertEqual(self._who(t),
                             ("category", [(self.avery, 1.0)]))
        # the bill's payments are hers on the by-person list
        r = self.c.get("/api/bills", params={"person": self.avery})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual({x["payee"]: x["person_part"]
                          for x in r.json()["bills"]}, {"Lessons": 175.0})

    def test_a_store_rule_still_comes_before_the_envelopes_category(self):
        c = self.conn
        shop = str(_merchant(c, "Corner Hardware"))
        at_shop = add_txn(c, self.m.replace(day=12), 20.0, "CORNER HARDWARE",
                          override="Lessons")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (shop, at_shop))
        self._set("merchant", shop, member=self.blake, new=True)
        self._set("category", "Lessons", member=self.avery, new=True)
        self.assertEqual(self._who(at_shop),
                         ("merchant", [(self.blake, 1.0)]))
        self.assertEqual(self._who(self.paid[0]),
                         ("category", [(self.avery, 1.0)]))

    def test_not_set_takes_the_category_rule_away_counted_first(self):
        rule = self._set("category", "Lessons", member=self.avery,
                         new=True)["rule"]
        dry = self._set("category", "Lessons", member=self.avery,
                        enabled=False, dry_run=True, version=rule["version"])
        self.assertEqual(dry["would_move"], 2)
        r = self.c.delete(f"/api/people/rules/{rule['id']}",
                          params={"version": rule["version"]})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill("Lessons")
        self.assertEqual((b["person"], b["person_state"]), (None, "unset"))
        self.assertIsNone(b["person_categories"][0]["rule"])

    def test_a_change_from_a_stale_tab_is_refused_not_saved_over(self):
        rule = self._set("category", "Lessons", member=self.avery,
                         new=True)["rule"]
        self._set("category", "Lessons", member=self.blake,
                  version=rule["version"])
        r = self.c.post("/api/people/rules", json={
            "kind": "category", "key": "Lessons", "member": "shared",
            "version": rule["version"]})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._bill("Lessons")["person"], self.blake)

    def test_the_category_is_named_as_the_charges_store_it(self):
        # the pool reads "SWIM_CLUB" and "Swim Club" as one category; a
        # rule is keyed by the stored spelling, so the bill names the one
        # its charges carry, and one that no charge carries yet as itself
        c = self.conn
        add_bill(c, "Swim club", 90.0, bill_type="envelope",
                 category="Swim Club", match_category=True)
        c.execute("UPDATE bills SET raw = raw - 'merchant_refs' - "
                  "'merchant_names' - 'merchant_pinned' - 'merchant_offered'"
                  " WHERE payee = 'Swim club'")
        b = self._bill("Swim club")
        self.assertEqual([k["category"] for k in b["person_categories"]],
                         ["Swim Club"])
        add_txn(c, self.m.replace(day=4), 30.0, "TRANSFER 0931",
                primary="SWIM_CLUB")
        b = self._bill("Swim club")
        self.assertEqual([k["category"] for k in b["person_categories"]],
                         ["SWIM CLUB"])

    def test_a_bill_with_a_store_names_its_store_not_its_category(self):
        c = self.conn
        shop = str(_merchant(c, "Lessons Studio"))
        c.execute("UPDATE bills SET raw = raw || %s WHERE payee = 'Lessons'",
                  (jsonb({"merchant_refs": [{"id": shop,
                                             "name": "Lessons Studio"}],
                          "merchant_pinned": True}),))
        b = self._bill("Lessons")
        self.assertEqual([s["merchant_id"] for s in b["person_stores"]],
                         [shop])
        self.assertNotIn("person_categories", b)

    def test_a_bill_matched_by_its_words_alone_names_nothing(self):
        add_bill(self.conn, "Zenith Water", 33.0,
                 next_due=TODAY.replace(day=28).isoformat())
        self.conn.execute(
            "UPDATE bills SET raw = raw - 'merchant_refs' - 'merchant_names'"
            " - 'merchant_pinned' - 'merchant_offered' "
            "WHERE payee = 'Zenith Water'")
        b = self._bill("Zenith Water")
        self.assertEqual(b["person_stores"], [])
        self.assertNotIn("person_categories", b)

    def test_naming_pools_costs_the_same_statements_for_many_bills(self):
        from oikonome.web.api_people import bill_stores

        def statements(n):
            for i in range(n):
                add_bill(self.conn, f"Invented Pool {n}-{i}", 20.0 + i,
                         bill_type="envelope", match_category=True,
                         category=f"Invented Pool {n}-{i}")
            self.conn.execute(
                "UPDATE bills SET raw = raw - 'merchant_refs' - "
                "'merchant_names' - 'merchant_pinned' - 'merchant_offered' "
                "WHERE payee LIKE %s", (f"Invented Pool {n}-%",))
            rows = self.conn.execute(
                "SELECT payee, amount, raw, category FROM bills WHERE "
                "active = 1 AND payee LIKE %s",
                (f"Invented Pool {n}-%",)).fetchall()
            seen = []
            real = self.conn.execute

            def spy(*a, **k):
                seen.append(a[0])
                return real(*a, **k)
            with unittest.mock.patch.object(self.conn, "execute", spy):
                got = bill_stores(self.conn, rows)
            self.assertEqual(len(got), n)
            self.assertTrue(all(len(v["person_categories"]) == 1
                                for v in got.values()))
            return len(seen)
        self.assertEqual(statements(2), statements(12))


class ABillTwoPeopleShareHoldsASplit(BillPersonBase):
    """A bill's store rule can hold a percentage split between two
    people."""

    def setUp(self):
        super().setUp()
        c = self.conn
        self.power = str(_merchant(c, "Northgrid Power"))
        add_bill(c, "Northgrid Power", 150.0,
                 next_due=self.m.replace(day=6).isoformat())
        self._stores([(self.power, "Northgrid Power")])
        self.paid = add_txn(c, self.m.replace(day=6), 150.0,
                            "NORTHGRID POWER", primary="RENT_AND_UTILITIES")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (self.power, self.paid))

    def _stores(self, refs):
        self.conn.execute(
            "UPDATE bills SET raw = (raw - 'merchant_names' - "
            "'merchant_offered') || %s WHERE payee = 'Northgrid Power'",
            (jsonb({"merchant_refs": [{"id": i, "name": n} for i, n in refs],
                    "merchant_pinned": bool(refs)}),))

    def _split(self, a=60, b=40):
        return [{"member": self.avery, "pct": a},
                {"member": self.blake, "pct": b}]

    def test_a_bill_is_split_sixty_forty_between_two_people(self):
        dry = self._set("merchant", self.power, people=self._split(),
                        new=True, dry_run=True)
        self.assertEqual((dry["saved"], dry["would_move"]), (False, 1))
        self._set("merchant", self.power, people=self._split(), new=True)
        self.assertEqual(self._who(self.paid), (
            "merchant", sorted([(self.avery, 0.6), (self.blake, 0.4)])))
        b = self._bill("Northgrid Power")
        self.assertEqual((b["person"], b["person_state"]), (None, "mixed"))
        self.assertEqual(b["person_split"], [
            {"member": self.avery, "pct": 60.0},
            {"member": self.blake, "pct": 40.0}])
        # each person's part of the payment, to the cent
        for who, part in ((self.avery, 90.0), (self.blake, 60.0)):
            r = self.c.get("/api/bills", params={"person": who})
            self.assertEqual({x["payee"]: x["person_part"]
                              for x in r.json()["bills"]},
                             {"Northgrid Power": part})

    def test_a_split_that_does_not_add_to_100_is_refused_never_evened(self):
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": self.power, "new": True,
            "people": self._split(60, 30)})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self._bill("Northgrid Power")["person_state"],
                         "unset")

    def test_a_bill_whose_stores_all_carry_one_split_shows_that_split(self):
        other = str(_merchant(self.conn, "Northgrid Power Online"))
        self._stores([(self.power, "Northgrid Power"),
                      (other, "Northgrid Power Online")])
        self._set("merchant", self.power, people=self._split(), new=True)
        # one store split, one with no rule: the stores differ
        b = self._bill("Northgrid Power")
        self.assertEqual((b["person_state"], b.get("person_split")),
                         ("mixed", None))
        # the same split, its people listed the other way round: one split
        self._set("merchant", other, people=self._split()[::-1], new=True)
        b = self._bill("Northgrid Power")
        self.assertEqual(b["person_state"], "mixed")
        self.assertEqual(sorted((p["member"], p["pct"])
                                for p in b["person_split"]),
                         sorted([(self.avery, 60.0), (self.blake, 40.0)]))
        # a different split at one store: mixed again, never one of them
        rule = b["person_stores"][1]["rule"]
        self._set("merchant", other, people=self._split(70, 30),
                  version=rule["version"])
        b = self._bill("Northgrid Power")
        self.assertEqual((b["person_state"], b.get("person_split")),
                         ("mixed", None))

    def test_a_paused_split_reads_as_mixed(self):
        rule = self._set("merchant", self.power, people=self._split(),
                         new=True)["rule"]
        r = self.c.post(f"/api/people/rules/{rule['id']}/enabled",
                        json={"enabled": False, "version": rule["version"]})
        self.assertEqual(r.status_code, 200, r.text)
        b = self._bill("Northgrid Power")
        self.assertEqual((b["person_state"], b.get("person_split")),
                         ("mixed", None))

    def test_a_category_pool_takes_a_split_too(self):
        c = self.conn
        add_bill(c, "Lessons", 260.0, bill_type="envelope", category="Lessons",
                 match_category=True)
        c.execute("UPDATE bills SET raw = raw - 'merchant_refs' - "
                  "'merchant_names' - 'merchant_pinned' - 'merchant_offered'"
                  " WHERE payee = 'Lessons'")
        add_txn(c, self.m.replace(day=3), 80.0, "CASH WITHDRAWAL",
                override="Lessons")
        self._set("category", "Lessons", people=self._split(), new=True)
        b = self._bill("Lessons")
        self.assertEqual(b["person_state"], "mixed")
        self.assertEqual([p["pct"] for p in b["person_split"]], [60.0, 40.0])


if __name__ == "__main__":
    unittest.main()
