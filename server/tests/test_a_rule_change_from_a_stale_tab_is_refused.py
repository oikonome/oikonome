"""A store or category person rule is changed only from what the person
saw (specs/person-attribution.md, "Doors"): every rule the list returns
carries a version, and a save, pause, resume or delete sent with a
version the rule no longer has is refused with words, never applied over
another tab's change. A save that names a version never recreates a
rule deleted since, and an explicit add never replaces a rule it did not
see. A rule whose store is no longer listed can still be paused and
deleted."""

import unittest

from oikonome.engine import people

from .test_a_persons_word_on_whose_a_charge_is_is_never_lost import (
    _client, _merchant)
from .util import TODAY, add_txn, make_db

STALE = "changed in another tab"


class ARuleChangeFromAStaleTabIsRefused(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.sam = people.add(self.conn, "Sam")["id"]
        self.alex = people.add(self.conn, "Alex")["id"]
        self.shop = _merchant(self.conn, "Invented Shop")
        for _ in range(3):
            t = add_txn(self.conn, TODAY, 9.0, "INVENTED SHOP")
            self.conn.execute("UPDATE transactions SET merchant_id = %s "
                              "WHERE id = %s", (self.shop, t))
        self.c = _client(self.conn)

    def _set(self, member, **extra):
        return self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": self.shop,
            "people": [{"member": member, "pct": 100}], **extra})

    def _listed(self):
        rules = self.c.get("/api/people/rules").json()["rules"]
        return rules[0] if rules else None

    def test_the_list_gives_each_rule_a_version_that_moves_with_it(self):
        self.assertEqual(self._set(self.sam, new=True).status_code, 200)
        v1 = self._listed()["version"]
        self.assertTrue(v1)
        self.assertEqual(self._set(self.alex, version=v1).status_code, 200)
        self.assertNotEqual(self._listed()["version"], v1)

    def test_a_pause_from_a_stale_tab_never_undoes_another_tabs_resume(self):
        self._set(self.sam, new=True)
        r = self._listed()
        rid = r["id"]
        self.c.post(f"/api/people/rules/{rid}/enabled",
                    json={"enabled": False, "version": r["version"]})
        paused = self._listed()["version"]
        # tab B resumes; tab A, still on the paused version, saves
        self.c.post(f"/api/people/rules/{rid}/enabled",
                    json={"enabled": True, "version": paused})
        stale = self._set(self.sam, enabled=False, version=paused)
        self.assertEqual(stale.status_code, 409)
        self.assertIn(STALE, stale.json()["detail"])
        dry = self._set(self.sam, enabled=False, version=paused,
                        dry_run=True)
        self.assertEqual(dry.status_code, 409)
        again = self.c.post(f"/api/people/rules/{rid}/enabled",
                            json={"enabled": False, "version": paused})
        self.assertEqual(again.status_code, 409)
        self.assertTrue(self._listed()["enabled"])

    def test_an_edit_opened_before_a_delete_never_brings_the_rule_back(self):
        self._set(self.sam, new=True)
        r = self._listed()
        gone = self.c.delete(f"/api/people/rules/{r['id']}?version="
                             + r["version"])
        self.assertEqual(gone.status_code, 200)
        late = self._set(self.alex, version=r["version"])
        self.assertEqual(late.status_code, 409)
        self.assertIsNone(self._listed())

    def test_a_delete_from_a_stale_tab_is_refused(self):
        self._set(self.sam, new=True)
        r = self._listed()
        self._set(self.alex, version=r["version"])
        late = self.c.delete(f"/api/people/rules/{r['id']}?version="
                             + r["version"])
        self.assertEqual(late.status_code, 409)
        self.assertIsNotNone(self._listed())

    def test_an_add_never_replaces_a_rule_it_did_not_see(self):
        self._set(self.sam, new=True)
        again = self._set(self.alex, new=True)
        self.assertEqual(again.status_code, 409)
        self.assertEqual(self._listed()["people"][0]["member"], self.sam)

    def test_a_rule_whose_store_is_gone_can_still_be_paused_and_deleted(self):
        self._set(self.sam, new=True)
        self.conn.execute("DELETE FROM transactions WHERE merchant_id = %s",
                          (self.shop,))
        self.conn.execute("DELETE FROM merchants WHERE id = %s", (self.shop,))
        r = self._listed()
        self.assertTrue(r["matches_nothing"])
        off = self.c.post(f"/api/people/rules/{r['id']}/enabled",
                          json={"enabled": False, "version": r["version"]})
        self.assertEqual(off.status_code, 200)
        r = self._listed()
        edit = self._set(self.alex, version=r["version"])
        self.assertEqual(edit.status_code, 404)
        self.assertIn("delete this rule", edit.json()["detail"])
        gone = self.c.delete(f"/api/people/rules/{r['id']}?version="
                             + r["version"])
        self.assertEqual(gone.status_code, 200)
        self.assertIsNone(self._listed())
