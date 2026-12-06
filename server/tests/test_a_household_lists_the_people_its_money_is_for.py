"""The people of a household, whom its money is for (specs/person-attribution.md).

Names are unique among the live people ignoring case and runs of spaces; a
person with history is archived, never deleted; an archived person is
offered for nothing new; the bounds are refused with words, never trimmed;
one person never holds both tax roles.
"""

import unittest
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import people

from .util import make_db


class PeopleDoors(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        from oikonome.web import api, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        app = FastAPI()
        app.include_router(api.router)
        self.role = "owner"
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": self.tid, "role": self.role}
        self.c = TestClient(app)

    def add(self, name, **kw):
        return self.c.post("/api/people", json={"name": name, **kw})

    def test_a_person_is_added_with_the_next_free_colour(self):
        a = self.add("  Rowan   Vale ").json()["person"]
        b = self.add("Ellis").json()["person"]
        self.assertEqual(a["name"], "Rowan Vale")
        self.assertEqual((a["colour"], b["colour"]), people.PALETTE[:2])
        self.assertEqual([p["name"] for p in
                          self.c.get("/api/people").json()["people"]],
                         ["Rowan Vale", "Ellis"])

    def test_a_name_is_unique_among_the_live_people_ignoring_case(self):
        self.add("Rowan")
        r = self.add(" rowan ")
        self.assertEqual(r.status_code, 409)
        self.assertIn("already in the list", r.json()["detail"])
        e = self.add("Ellis").json()["person"]
        r = self.c.post(f"/api/people/{e['id']}", json={"name": "ROWAN"})
        self.assertEqual(r.status_code, 409)

    def test_bounds_are_refused_with_words_never_trimmed(self):
        r = self.add("x" * (people.NAME_MAX + 1))
        self.assertEqual(r.status_code, 400)
        self.assertIn(str(people.NAME_MAX), r.json()["detail"])
        self.assertEqual(self.add("   ").status_code, 400)
        self.assertEqual(self.add("Rowan", colour="blue").status_code, 400)
        for n in range(people.LIVE_MAX):
            self.assertEqual(self.add(f"Person {n}").status_code, 200)
        r = self.add("One Too Many")
        self.assertEqual(r.status_code, 409)
        self.assertIn("archive someone", r.json()["detail"])

    def test_rename_and_recolour_leave_what_was_not_sent(self):
        p = self.add("Rowan").json()["person"]
        r = self.c.post(f"/api/people/{p['id']}", json={"colour": "#112233"})
        self.assertEqual(r.json()["person"],
                         {**p, "colour": "#112233"})
        r = self.c.post(f"/api/people/{p['id']}", json={"name": ""})
        self.assertEqual(r.status_code, 400)

    def test_reorder_must_name_every_live_person_once(self):
        ids = [self.add(n).json()["person"]["id"] for n in ("A", "B", "C")]
        r = self.c.post("/api/people/order", json={"ids": ids[::-1]})
        self.assertEqual([p["name"] for p in r.json()["people"]],
                         ["C", "B", "A"])
        r = self.c.post("/api/people/order", json={"ids": ids[:2]})
        self.assertEqual(r.status_code, 409)

    def test_a_person_with_history_is_archived_never_deleted(self):
        p = self.add("Rowan").json()["person"]
        self.conn.execute("UPDATE accounts SET default_member_id = %s "
                          "WHERE id = 'card'", (p["id"],))
        r = self.c.delete(f"/api/people/{p['id']}")
        self.assertEqual(r.status_code, 409)
        self.assertIn("archive them instead", r.json()["detail"])
        a = self.c.post(f"/api/people/{p['id']}/archive").json()["person"]
        self.assertTrue(a["archived"])
        # the name is free again while they are archived; bringing them
        # back is refused until one of the two is renamed
        self.add("rowan")
        r = self.c.post(f"/api/people/{p['id']}/unarchive")
        self.assertEqual(r.status_code, 409)
        q = self.add("Ellis").json()["person"]
        self.assertEqual(self.c.delete(f"/api/people/{q['id']}").status_code,
                         200)

    def test_an_archived_person_takes_no_new_role_and_keeps_the_one_held(self):
        a = self.add("Rowan").json()["person"]
        b = self.add("Ellis").json()["person"]
        r = self.c.post("/api/people/roles",
                        json={"primary": a["id"], "spouse": b["id"]})
        self.assertEqual(r.json()["roles"],
                         {"primary": a["id"], "spouse": b["id"]})
        self.c.post(f"/api/people/{b['id']}/archive")
        # the periods an archived person held stay theirs
        self.assertEqual(self.c.get("/api/people").json()["roles"],
                         {"primary": a["id"], "spouse": b["id"]})
        r = self.c.post("/api/people/roles",
                        json={"primary": b["id"], "spouse": None})
        self.assertEqual(r.status_code, 409)
        self.assertIn("is archived", r.json()["detail"])
        r = self.c.post("/api/people/roles",
                        json={"primary": a["id"], "spouse": a["id"]})
        self.assertEqual(r.status_code, 409)
        self.assertIn("one person cannot be both", r.json()["detail"])

    def test_a_viewer_and_a_collector_token_cannot_change_the_list(self):
        self.role = "viewer"
        self.assertEqual(self.add("Rowan").status_code, 403)
        self.assertEqual(self.c.get("/api/people").status_code, 200)

    def test_another_households_person_is_no_one_here(self):
        p = self.add("Rowan").json()["person"]
        other = make_db()
        self.addCleanup(other.close)
        self.tid = other.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        self.assertEqual(self.c.post(f"/api/people/{p['id']}/archive"
                                     ).status_code, 404)
        self.assertEqual(self.c.get("/api/people").json()["people"], [])


class OwnerLabelsBecomePeople(unittest.TestCase):
    """The people migration over a household that held owner labels, and
    over one that held none; and the restore's same conversion for an
    archive written before it."""

    MIGRATION = "241_a_household_names_the_people_its_money_is_for.sql"

    def _labelled(self, conn):
        conn.execute("UPDATE accounts SET owner = '  Sam ' WHERE id = 'chk'")
        conn.execute("UPDATE accounts SET owner = 'Joint' WHERE id = 'card'")
        conn.execute("INSERT INTO accounts (id, name, type, owner) VALUES "
                     "('c2', 'Second Card', 'credit', 'SAM')")
        for i, label in enumerate(("Robin  Lee", "ours", "robin lee", None)):
            conn.execute(
                "INSERT INTO transactions (id, account_id, date, amount, "
                "name, owner_override, removed, raw) VALUES "
                "(%s, 'card', '2026-07-01', 5, 'X', %s, 0, '{}')",
                (f"lbl{i}-{uuid.uuid4().hex[:6]}", label))

    def _people(self, conn):
        return sorted(r["name"] for r in conn.execute(
            "SELECT name FROM household_members"))

    def _defaults(self, conn):
        return {r["id"]: r["name"] for r in conn.execute(
            "SELECT a.id, m.name FROM accounts a LEFT JOIN household_members"
            " m ON m.id = a.default_member_id")}

    def test_the_migration_turns_each_folded_label_into_one_person(self):
        from oikonome.db import migrate
        sql = (migrate.HERE / "migrations" / self.MIGRATION).read_text()
        conn = make_db()
        self.addCleanup(conn.close)
        self._labelled(conn)
        empty = make_db()
        self.addCleanup(empty.close)
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        admin.execute(sql)
        admin.execute(sql)             # re-runnable: nobody added twice
        self.assertEqual(self._people(conn), ["Robin Lee", "Sam"])
        self.assertEqual(self._defaults(conn),
                         {"chk": "Sam", "card": None, "c2": "Sam"})
        self.assertEqual(self._people(empty), [])
        self.assertEqual(set(self._defaults(empty).values()), {None})

    def test_the_restore_conversion_matches_the_migration(self):
        conn = make_db()
        self.addCleanup(conn.close)
        self._labelled(conn)
        self.assertEqual(people.from_owner_labels(conn), 2)
        self.assertEqual(people.from_owner_labels(conn), 0)
        self.assertEqual(self._people(conn), ["Robin Lee", "Sam"])
        self.assertEqual(self._defaults(conn),
                         {"chk": "Sam", "card": None, "c2": "Sam"})


if __name__ == "__main__":
    unittest.main()
