"""Nothing by person is shown, or written, until the household lists two
active people (specs/person-attribution.md, "Shown only with two people").

People, not logins, turn it on. Below two, every reply is what it was
before there were people: no row carries `people`, the person filter and
every by-person door answer 409 with words, and the old owner doors save
their label only. Nothing stored changes when the views hide, and it all
applies again once a second person is active. A person a role names is
archived, never deleted, and the refusal says how to move the role. An old
owner label is an answered account after the people migration and after a
restore of an archive written before it; an old client's clear asks the
account again.
"""

import unittest
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import people
from oikonome.engine.compat import jsonb

from .util import TODAY, add_txn, make_db, write_config

MIGRATION = "241_a_household_names_the_people_its_money_is_for.sql"


def _tid(conn):
    return conn.execute("SELECT current_setting('app.tenant_id') AS t"
                        ).fetchone()["t"]


def _client(conn):
    from oikonome.web import api, security
    from oikonome.web.session_user import current_user
    security._limiter._hits.clear()
    app = FastAPI()
    app.include_router(api.router)
    tid = _tid(conn)
    app.dependency_overrides[current_user] = lambda: {
        "tenant_id": tid, "role": "owner"}
    return TestClient(app)


def _stored(conn) -> dict:
    """Everything by person the household holds."""
    q = {"rules": "SELECT kind, key, shares, enabled FROM person_rules "
                  "ORDER BY kind, key",
         "edits": "SELECT id, people_override FROM transactions "
                  "WHERE people_override IS NOT NULL ORDER BY id",
         "lines": "SELECT txn_id, line, people FROM transaction_splits "
                  "WHERE people IS NOT NULL ORDER BY txn_id, line",
         "accounts": "SELECT id, default_member_id, default_member_set_at "
                     "FROM accounts ORDER BY id",
         "roles": "SELECT role, member_id, since FROM member_roles "
                  "ORDER BY role, since NULLS FIRST"}
    return {k: [dict(r) for r in conn.execute(v)] for k, v in q.items()}


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.c = _client(self.conn)
        self.t = add_txn(self.conn, TODAY, 40.0, "CORNER GYM",
                         primary="PERSONAL_CARE", account="card")
        self.u = add_txn(self.conn, TODAY, 12.5, "CONTOSO MARKET",
                         primary="FOOD_AND_DRINK", account="chk")

    def rows(self, **q):
        r = self.c.get("/api/transactions",
                       params={"y": TODAY.year, "m": TODAY.month, **q})
        return r

    def shown(self):
        return self.c.get("/api/people").json()["shown"]

    def doors(self, who: str, rule_id: str):
        """Every by-person write, each as (label, response)."""
        c = self.c
        return [
            ("charge", c.post(f"/api/transactions/{self.t}/people",
                              json={"member": who})),
            ("charge clear", c.delete(f"/api/transactions/{self.t}/people")),
            ("rule", c.post("/api/people/rules", json={
                "kind": "category", "key": "TRAVEL", "member": who})),
            ("rule dry run", c.post("/api/people/rules", json={
                "kind": "category", "key": "TRAVEL", "member": who,
                "dry_run": True})),
            ("rule off", c.post(f"/api/people/rules/{rule_id}/enabled",
                                json={"enabled": False})),
            ("rule seen", c.post(f"/api/people/rules/{rule_id}/seen")),
            ("rule delete", c.delete(f"/api/people/rules/{rule_id}")),
            ("account", c.post("/api/accounts/card/person",
                               json={"member": who})),
            ("account dry run", c.post("/api/accounts/card/person",
                                       json={"member": who,
                                             "dry_run": True})),
        ]

    def give_history(self, alex, sam):
        """A rule, a hand edit and an account's person, written while the
        household had two people."""
        rid = self.c.post("/api/people/rules", json={
            "kind": "category", "key": "FOOD_AND_DRINK", "member": sam}
        ).json()["rule"]["id"]
        self.assertEqual(self.c.post(f"/api/transactions/{self.t}/people",
                                     json={"member": alex}).status_code, 200)
        self.assertEqual(self.c.post("/api/accounts/card/person",
                                     json={"member": alex}).status_code, 200)
        return rid


class BelowTwoNothingIsShown(_Household):
    def test_a_one_person_household_sees_nothing_by_person(self):
        self.conn.execute("UPDATE accounts SET owner = 'Joint' "
                          "WHERE id = 'chk'")
        before_rows = self.rows().json()
        before_owners = self.c.get("/api/owners").json()
        people.add(self.conn, "Alex")
        self.assertFalse(self.shown())
        # the ledger reply is the one a household with no people gets
        self.assertEqual(self.rows().json(), before_rows)
        self.assertTrue(all("people" not in x
                            for x in self.rows().json()["rows"]))
        self.assertEqual(self.c.get("/api/owners").json(), before_owners)
        r = self.rows(person="shared")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"], people.NOT_SHOWN)

    def test_two_members_without_logins_turn_it_on(self):
        tid = _tid(self.conn)
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        logins = admin.execute("SELECT count(*) AS n FROM users WHERE "
                               "tenant_id = %s", (tid,)).fetchone()["n"]
        self.assertEqual(logins, 0)
        people.add(self.conn, "Alex")
        self.assertFalse(self.shown())
        people.add(self.conn, "Sam")
        self.assertTrue(self.shown())
        self.assertTrue(all("people" in x
                            for x in self.rows().json()["rows"]))
        self.assertEqual(self.rows(person="shared").status_code, 200)

    def test_archiving_down_to_one_member_hides_every_by_person_view_and_stores_nothing(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        self.give_history(alex, sam)
        held = _stored(self.conn)
        people.archive(self.conn, sam)
        self.assertFalse(self.shown())
        self.assertTrue(all("people" not in x
                            for x in self.rows().json()["rows"]))
        self.assertEqual(self.rows(person=alex).status_code, 409)
        self.assertEqual(_stored(self.conn), held)

    def test_adding_a_second_member_shows_them_with_past_rules_applied(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        self.give_history(alex, sam)
        people.archive(self.conn, sam)
        held = _stored(self.conn)
        # a second person again: everything said before applies at once
        people.unarchive(self.conn, sam)
        self.assertTrue(self.shown())
        self.assertEqual(_stored(self.conn), held)
        rows = {x["id"]: x for x in self.rows().json()["rows"]}
        self.assertEqual(rows[self.u]["people"]["words"],
                         "Sam — category rule")
        self.assertEqual(rows[self.t]["people"]["words"],
                         "Alex — your choice")
        self.assertEqual(set(x["id"] for x in
                             self.rows(person=sam).json()["rows"]), {self.u})

    def test_a_by_person_write_from_a_stale_tab_is_refused_with_words(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        rid = self.give_history(alex, sam)
        # another tab archives Sam; this one still shows two people
        people.archive(self.conn, sam)
        held = _stored(self.conn)
        for label, r in self.doors(alex, rid):
            self.assertEqual(r.status_code, 409, (label, r.text))
            self.assertEqual(r.json()["detail"], people.NOT_SHOWN, label)
        self.assertEqual(_stored(self.conn), held)


class EveryPromptNamingPeopleIsSilentBelowTwo(_Household):
    def _split_with_sam(self, sam):
        from oikonome.engine import splits
        splits.set_split(self.conn, self.t, [
            {"category": "PERSONAL_CARE", "amount": 30},
            {"category": "TRAVEL", "amount": 10}])
        self.conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                          "txn_id = %s AND line = 2",
                          (jsonb([{"member": sam, "pct": 100}]), self.t))

    def _preview(self):
        r = self.c.put(f"/api/transactions/{self.t}/split", json={
            "parts": [{"category": "PERSONAL_CARE", "amount": 20},
                      {"category": "TRAVEL", "amount": 20}],
            "dry_run": True})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["drops"]

    def test_a_split_preview_names_no_one_below_two_members(self):
        people.add(self.conn, "Alex")
        sam = people.add(self.conn, "Sam")["id"]
        self._split_with_sam(sam)
        self.assertEqual([d["words"] for d in self._preview()],
                         ["Sam — your choice"])
        people.archive(self.conn, sam)
        self.assertEqual(self._preview(), [])

    def test_the_rules_list_and_the_doctor_name_no_rule_below_two(self):
        from oikonome.web import doctor
        people.add(self.conn, "Alex")
        sam = people.add(self.conn, "Sam")["id"]
        self.c.post("/api/people/rules", json={
            "kind": "category", "key": "TRAVEL", "member": sam})
        self.conn.execute("UPDATE person_rules SET enabled = false, "
                          "disabled_reason = 'merged into another'")

        def named():
            return [r for r in doctor.checks(_tid(self.conn))
                    if r["name"] == "people rules turned off by a merge"]
        self.assertEqual(len(self.c.get("/api/people/rules").json()["rules"]),
                         1)
        self.assertEqual(len(named()), 1)
        people.archive(self.conn, sam)
        self.assertEqual(self.c.get("/api/people/rules").json()["rules"], [])
        self.assertEqual(named(), [])


class AnAccountsPersonFollowsItsAccount(_Household):
    def _pair(self, acct):
        r = self.conn.execute(
            "SELECT default_member_id, default_member_set_at FROM accounts "
            "WHERE id = %s", (acct,)).fetchone()
        return (str(r["default_member_id"]) if r["default_member_id"]
                else None, r["default_member_set_at"] is not None)

    def test_a_relinked_account_keeps_its_person_and_when_it_was_answered(self):
        from oikonome.sync import adopt
        alex = people.add(self.conn, "Alex")["id"]
        people.add(self.conn, "Sam")
        self.c.post("/api/accounts/card/person", json={"member": alex})
        self.assertTrue(adopt._rewrite_account_id(self.conn, "card",
                                                  "card-new", "it1"))
        self.assertEqual(self._pair("card-new"), (alex, True))
        rows = {x["id"]: x for x in self.rows().json()["rows"]}
        self.assertEqual(rows[self.t]["people"]["words"],
                         "Alex — account default")

    def test_a_merged_restore_moves_the_pair_onto_a_never_answered_account(self):
        from oikonome.sync import adopt
        for live_answer in ("never", "shared"):
            c = make_db()
            self.addCleanup(c.close)
            alex = people.add(c, "Alex")["id"]
            people.add(c, "Sam")
            c.execute("INSERT INTO items (id, aggregator, institution_id, "
                      "institution_name, status, access_token, "
                      "tx_update_status) VALUES ('old-it', 'plaid', 'ins_x',"
                      " 'Northwind Bank', 'restored', NULL, "
                      "'HISTORICAL_UPDATE_COMPLETE'), ('new-it', 'plaid', "
                      "'ins_x', 'Northwind Bank', 'ok', 'tok', "
                      "'HISTORICAL_UPDATE_COMPLETE')")
            for aid, iid in (("old-c", "old-it"), ("live-c", "new-it")):
                c.execute("INSERT INTO accounts (id, item_id, name, type, "
                          "mask, raw) VALUES (%s, %s, 'Blue card', 'credit',"
                          " '4242', %s)", (aid, iid, jsonb({
                              "account_id": aid, "type": "credit"})))
            add_txn(c, "2024-03-01", 8.0, "CORNER GYM", account="old-c")
            add_txn(c, TODAY, 6.0, "CONTOSO MARKET", account="live-c")
            c.execute("UPDATE accounts SET default_member_id = %s, "
                      "default_member_set_at = now() WHERE id = 'old-c'",
                      (alex,))
            if live_answer == "shared":
                c.execute("UPDATE accounts SET default_member_set_at = now()"
                          " WHERE id = 'live-c'")
            merged, _n = adopt.merge_restored_onto_live(c, ["old-c"])
            self.assertEqual([m["account_id"] for m in merged], ["live-c"])
            r = c.execute("SELECT default_member_id, default_member_set_at "
                          "FROM accounts WHERE id = 'live-c'").fetchone()
            got = (str(r["default_member_id"]) if r["default_member_id"]
                   else None, r["default_member_set_at"] is not None)
            self.assertEqual(got, (alex, True) if live_answer == "never"
                             else (None, True), live_answer)


class TheAccountDoorJudgesUnderTheLock(_Household):
    def test_an_account_moved_after_the_count_is_not_saved(self):
        from unittest import mock
        alex = people.add(self.conn, "Alex")["id"]
        people.add(self.conn, "Sam")
        real = people.lock_for_request

        def relink_meanwhile(conn):
            real(conn)
            # a relink moved the account to a new id after the count
            conn.execute("UPDATE transactions SET account_id = 'chk' "
                         "WHERE account_id = 'card'")
            conn.execute("DELETE FROM accounts WHERE id = 'card'")
        with mock.patch.object(people, "lock_for_request",
                               side_effect=relink_meanwhile):
            r = self.c.post("/api/accounts/card/person",
                            json={"member": alex})
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("reload", r.json()["detail"])


class TheTwoRoleDoor(_Household):
    def test_a_role_left_out_is_left_as_it_is(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        self.c.post("/api/people/roles", json={"primary": alex,
                                               "spouse": None})
        r = self.c.post("/api/people/roles", json={"spouse": sam})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["roles"], {"primary": alex, "spouse": sam})

    def test_one_person_is_never_both_on_any_day(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        # the spouse role moved to Alex on a date and back to Sam later
        self.conn.execute(
            "INSERT INTO member_roles (role, member_id, since) VALUES "
            "('spouse', %s, NULL), ('spouse', %s, '2024-05-01'), "
            "('spouse', %s, '2025-02-01')", (sam, alex, sam))
        r = self.c.post("/api/people/roles", json={"primary": alex})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("both", r.json()["detail"])
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM member_roles WHERE role = 'primary'"
        ).fetchone()["n"], 0)


class APersonARoleNamesIsKept(_Household):
    def test_a_person_named_only_by_a_card_user_or_a_role_is_archived_not_deleted(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        self.c.post("/api/people/roles", json={"primary": alex,
                                               "spouse": sam})
        r = self.c.delete(f"/api/people/{sam}")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.c.post(f"/api/people/{sam}/archive"
                                     ).status_code, 200)
        self.assertEqual(self.c.get("/api/people").json()["roles"],
                         {"primary": alex, "spouse": sam})
        self.assertTrue(self.conn.execute(
            "SELECT 1 FROM member_roles WHERE member_id = %s",
            (sam,)).fetchone())
        # a person only a card user names is kept the same way
        robin = people.add(self.conn, "Robin")["id"]
        self.conn.execute(
            "INSERT INTO card_users (account_id, token, member_id, "
            "named_at) VALUES ('card', %s, %s, now())",
            ("u:00000000:" + "1" * 32, robin))
        self.assertEqual(people.history_of(self.conn, uuid.UUID(robin)),
                         "card user")
        r = self.c.delete(f"/api/people/{robin}")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"],
                         "Robin has history — archive them instead")
        self.assertEqual(self.c.post(f"/api/people/{robin}/archive"
                                     ).status_code, 200)
        self.assertTrue(self.conn.execute(
            "SELECT 1 FROM card_users WHERE member_id = %s",
            (robin,)).fetchone())

    def test_removing_a_person_who_holds_a_role_says_how(self):
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        self.c.post("/api/people/roles", json={"primary": alex,
                                               "spouse": sam})
        # a rule names Sam too: the role is what the Household card moves
        self.c.post("/api/people/rules", json={
            "kind": "category", "key": "TRAVEL", "member": sam})
        r = self.c.delete(f"/api/people/{sam}")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(
            r.json()["detail"],
            "Sam holds the spouse role — give that role's periods to "
            "someone else first, or archive Sam instead")
        self.assertEqual(people.history_of(self.conn, uuid.UUID(sam)),
                         "role")
        # a person named by a rule only keeps today's words
        robin = people.add(self.conn, "Robin")["id"]
        self.c.post("/api/people/rules", json={
            "kind": "category", "key": "PERSONAL_CARE", "member": robin})
        r = self.c.delete(f"/api/people/{robin}")
        self.assertEqual(r.json()["detail"],
                         "Robin has history — archive them instead")
        # and a person nothing names goes
        lee = people.add(self.conn, "Lee")["id"]
        self.assertEqual(self.c.delete(f"/api/people/{lee}").status_code,
                         200)


class TheOldOwnerDoors(_Household):
    def _acct(self, acct="card"):
        return self.conn.execute(
            "SELECT owner, default_member_id, default_member_set_at "
            "FROM accounts WHERE id = %s", (acct,)).fetchone()

    def test_the_old_owner_doors_write_no_person_below_two_members(self):
        people.add(self.conn, "Alex")
        held = _stored(self.conn)
        for owner in ("Alex", "Joint", ""):
            r = self.c.post("/api/accounts/card/owner", json={"owner": owner})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self._acct()["owner"], owner or None)
            r = self.c.post(f"/api/transactions/{self.t}/owner",
                            json={"owner": owner})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_stored(self.conn), held)

    def test_an_old_owner_clear_asks_the_account_again(self):
        alex = people.add(self.conn, "Alex")["id"]
        people.add(self.conn, "Sam")
        self.c.post("/api/accounts/card/owner", json={"owner": "alex"})
        a = self._acct()
        self.assertEqual(str(a["default_member_id"]), alex)
        self.assertIsNotNone(a["default_member_set_at"])
        # a word meaning everyone is Shared on purpose: answered
        self.c.post("/api/accounts/card/owner", json={"owner": "Joint"})
        a = self._acct()
        self.assertIsNone(a["default_member_id"])
        self.assertIsNotNone(a["default_member_set_at"])
        # a label taken away said "no owner": never answered, asked again
        self.c.post("/api/accounts/card/owner", json={"owner": ""})
        a = self._acct()
        self.assertEqual((a["owner"], a["default_member_id"],
                          a["default_member_set_at"]), (None, None, None))

    def test_a_label_naming_no_one_is_refused_once_people_are_shown(self):
        # with two people the account is answered by person: a label
        # naming no one would be saved and never read, so an older phone
        # is told in words instead, and nothing is written
        alex = people.add(self.conn, "Alex")["id"]
        people.add(self.conn, "Sam")
        self.c.post("/api/accounts/card/person", json={"member": alex})
        held = self._acct()
        r = self.c.post("/api/accounts/card/owner", json={"owner": "Robin"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("by person", r.json()["detail"])
        self.assertEqual(dict(self._acct()), dict(held))


class OldLabelsAreAnsweredAccounts(unittest.TestCase):
    def _labelled(self, conn):
        conn.execute("UPDATE accounts SET owner = ' Alex ' WHERE id = 'chk'")
        conn.execute("UPDATE accounts SET owner = 'Joint' WHERE id = 'card'")
        conn.execute("INSERT INTO accounts (id, name, type) VALUES "
                     "('c3', 'Third Card', 'credit')")
        # Shared on purpose, given before an old label is converted
        conn.execute("INSERT INTO accounts (id, name, type, owner, "
                     "default_member_set_at) VALUES ('c4', 'Fourth Card', "
                     "'credit', 'Alex', now())")

    def _answers(self, conn):
        return {r["id"]: (r["name"], r["default_member_set_at"] is not None)
                for r in conn.execute(
                    "SELECT a.id, m.name, a.default_member_set_at FROM "
                    "accounts a LEFT JOIN household_members m ON "
                    "m.id = a.default_member_id")}

    WANT = {"chk": ("Alex", True), "card": (None, True),
            "c3": (None, False), "c4": (None, True)}

    def test_an_old_owner_label_is_an_answered_account_after_241_and_after_a_restore(self):
        from oikonome.db import migrate
        # the migration, over a household that held labels
        conn = make_db()
        self.addCleanup(conn.close)
        self._labelled(conn)
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        sql = (migrate.HERE / "migrations" / MIGRATION).read_text()
        admin.execute(sql)
        admin.execute(sql)                 # re-runnable
        self.assertEqual(self._answers(conn), self.WANT)
        self.assertFalse(admin.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = "
            "'household_members' AND column_name = 'role'").fetchone())
        # the restore's conversion of an archive written before people
        conn = make_db()
        self.addCleanup(conn.close)
        self._labelled(conn)
        people.from_owner_labels(conn)
        people.from_owner_labels(conn)
        self.assertEqual(self._answers(conn), self.WANT)

    def test_a_restored_accounts_person_and_its_answer_move_as_one(self):
        from oikonome.sync import landers
        ctx = landers.Ctx.__new__(landers.Ctx)
        here = str(uuid.uuid4())
        ctx.people, ctx.people_map = {here}, {}
        gone = str(uuid.uuid4())
        stamp = "2026-01-05T10:00:00+00:00"
        got = landers._account_person(
            {"default_member_id": gone, "default_member_set_at": stamp}, ctx)
        self.assertEqual(got, {"default_member_id": None,
                               "default_member_set_at": None})
        got = landers._account_person(
            {"default_member_id": here, "default_member_set_at": stamp}, ctx)
        self.assertEqual(got["default_member_id"], here)
        self.assertIsNotNone(got["default_member_set_at"])
        got = landers._account_person(
            {"default_member_id": "", "default_member_set_at": stamp}, ctx)
        self.assertEqual(got["default_member_id"], None)
        self.assertIsNotNone(got["default_member_set_at"])


if __name__ == "__main__":
    unittest.main()
