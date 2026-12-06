"""On the public demo the household's people settings are refused, as
adding and renaming a person already are: the login is shared, so one
visitor archiving, removing or reordering the people, moving a role, or
naming whose an account, a card user or an Amazon account is would change
the household every later visitor sees. Saying whose one charge is stays
open, like the demo's other edits of a charge, and the hourly reset puts it
back.
"""

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.engine import people
from oikonome.web import demoguard

from .util import TODAY, add_txn, make_db, write_config

PERSON = "00000000-0000-4000-8000-000000000001"
RULE = "00000000-0000-4000-8000-000000000002"


def _client(conn):
    from oikonome.web import api, security
    from oikonome.web.session_user import current_user
    security._limiter._hits.clear()
    app = FastAPI()
    app.include_router(api.router)
    tid = conn.execute("SELECT current_setting('app.tenant_id') AS t"
                       ).fetchone()["t"]
    app.dependency_overrides[current_user] = lambda: {
        "tenant_id": tid, "role": "owner"}
    return TestClient(app)


class DemoRefusesPeopleSettings(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, demo_mode=True)
        demoguard._cache.clear()
        self.addCleanup(demoguard._cache.clear)
        self.alex = people.add(self.conn, "Alex")["id"]
        self.sam = people.add(self.conn, "Sam")["id"]
        self.c = _client(self.conn)

    def _refused(self, method, path, body=None):
        r = self.c.request(method, path, json=body)
        self.assertEqual(r.status_code, 403, f"{method} {path}: {r.text}")
        self.assertEqual(r.json()["detail"], demoguard.DENIED)

    def test_reordering_people_is_refused(self):
        self._refused("POST", "/api/people/order",
                      {"ids": [self.sam, self.alex]})

    def test_moving_a_role_is_refused(self):
        self._refused("POST", "/api/people/roles", {"primary": self.sam})

    def test_archiving_a_person_is_refused(self):
        self._refused("POST", f"/api/people/{self.sam}/archive")

    def test_unarchiving_a_person_is_refused(self):
        self._refused("POST", f"/api/people/{PERSON}/unarchive")

    def test_removing_a_person_is_refused(self):
        self._refused("DELETE", f"/api/people/{self.sam}")

    def test_naming_an_accounts_person_is_refused(self):
        self._refused("POST", "/api/accounts/card/person",
                      {"member": self.sam})

    def test_the_older_account_label_door_is_refused(self):
        for owner in ("Sam", ""):
            self._refused("POST", "/api/accounts/card/owner",
                          {"owner": owner})
        row = self.conn.execute(
            "SELECT default_member_id, default_member_set_at FROM accounts "
            "WHERE id = 'card'").fetchone()
        self.assertEqual((row["default_member_id"],
                          row["default_member_set_at"]), (None, None))

    def test_naming_a_card_user_is_refused(self):
        self._refused("POST", "/api/people/card-users",
                      {"account_id": "card", "token": "a1",
                       "member": self.sam})

    def test_naming_an_amazon_accounts_person_is_refused(self):
        self._refused("POST", "/api/people/amazon-accounts",
                      {"account": "Household", "member": self.sam})

    def test_switching_a_rule_on_or_off_is_refused(self):
        self._refused("POST", f"/api/people/rules/{RULE}/enabled",
                      {"enabled": False})

    def test_marking_a_rule_seen_is_refused(self):
        self._refused("POST", f"/api/people/rules/{RULE}/seen")

    def test_deleting_a_rule_is_refused(self):
        self._refused("DELETE", f"/api/people/rules/{RULE}")

    def test_nothing_refused_changed_the_people(self):
        before = people.list_people(self.conn)
        self.c.post(f"/api/people/{self.sam}/archive")
        self.c.delete(f"/api/people/{self.alex}")
        self.assertEqual(people.list_people(self.conn), before)

    def test_saying_whose_one_charge_is_still_works(self):
        t = add_txn(self.conn, TODAY, 40.0, "CORNER BAKERY")
        r = self.c.post(f"/api/transactions/{t}/people",
                        json={"member": self.sam})
        self.assertEqual(r.status_code, 200, r.text)
        stored = self.conn.execute(
            "SELECT people_override FROM transactions WHERE id = %s",
            (t,)).fetchone()["people_override"]
        self.assertEqual([s["member"] for s in stored], [self.sam])
        r = self.c.delete(f"/api/transactions/{t}/people")
        self.assertEqual(r.status_code, 200, r.text)


if __name__ == "__main__":
    unittest.main()
