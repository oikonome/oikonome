"""An account's person: one state, one list, one door
(specs/person-attribution.md, "An account's person").

Every account the household counts has exactly one state: a person,
Shared on purpose, or never answered. `GET /people/accounts` lists every
one of them, never answered first; the setup's first step and the "N
accounts have no person yet" line are filters of that list; the one door,
`POST /accounts/{id}/person`, changes any state to a person or Shared at
any time. A linked group of accounts is one account here: it is listed
once, any member's id answers it, and the answer is written on every
member. Its person is decided from every member's stored answer — never
from which member ranks first, is hidden, or has the live feed — so a
link, a failover, a reorder, a hide or an unlink changes no stored answer
and no charge's person. A relink and a restore carry the person and when
it was answered as one pair.
"""

from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.engine import attribution, links, people
from oikonome.engine.compat import jsonb

from .util import TODAY, add_txn, make_db, write_config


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


def _pair(conn, acct):
    r = conn.execute("SELECT default_member_id, default_member_set_at FROM "
                     "accounts WHERE id = %s", (acct,)).fetchone()
    return (str(r["default_member_id"]) if r["default_member_id"] else None,
            r["default_member_set_at"])


def _copy(conn, aid, name="Blue card (file)", item="it1"):
    """A second account standing for the same card, as a file import or a
    second feed makes one."""
    conn.execute("INSERT INTO accounts (id, item_id, name, type, mask) "
                 "VALUES (%s, %s, %s, 'credit', '4242')", (aid, item, name))


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.c = _client(self.conn)
        self.conn.execute("UPDATE accounts SET display_name = 'Blue card', "
                          "mask = '4242' WHERE id = 'card'")
        self.t = add_txn(self.conn, TODAY, 37.0, "CORNER GYM",
                         primary="PERSONAL_CARE", account="card")
        self.u = add_txn(self.conn, TODAY, 12.5, "CONTOSO MARKET",
                         primary="FOOD_AND_DRINK", account="chk")
        self.alex = people.add(self.conn, "Alex")["id"]
        self.sam = people.add(self.conn, "Sam")["id"]

    def listing(self):
        r = self.c.get("/api/people/accounts")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def states(self):
        return {a["id"]: (a["state"], a["member"])
                for a in self.listing()["accounts"]}

    def answer(self, acct, member, **extra):
        return self.c.post(f"/api/accounts/{acct}/person",
                           json={"member": member, **extra})


class OneStateOneListOneDoor(_Household):
    def test_an_answered_account_can_be_given_another_person(self):
        for who, want in ((self.alex, ("person", self.alex)),
                          (self.sam, ("person", self.sam)),
                          ("shared", ("shared", None)),
                          (self.alex, ("person", self.alex))):
            r = self.answer("card", who)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self.states()["card"], want, who)
        # each save stamps when it was answered, Shared included
        self.answer("card", None)
        member, stamp = _pair(self.conn, "card")
        self.assertIsNone(member)
        self.assertIsNotNone(stamp)

    def test_the_account_list_carries_every_state(self):
        self.answer("card", self.sam)
        self.conn.execute("INSERT INTO accounts (id, item_id, name, type) "
                          "VALUES ('sav', 'it1', 'Rainy Day', 'depository')")
        self.answer("sav", "shared")
        # not anyone's in the household: a business's, a hidden one, one
        # left out of the budget
        ent = self.conn.execute(
            "INSERT INTO business_entity (name, structure) VALUES "
            "('Contoso Repairs', 'sole_prop') RETURNING id").fetchone()["id"]
        for aid, name in (("biz", "Shop card"), ("gone", "Old card"),
                          ("out", "Brokerage")):
            self.conn.execute("INSERT INTO accounts (id, item_id, name, type)"
                              " VALUES (%s, 'it1', %s, 'credit')",
                              (aid, name))
        self.conn.execute("UPDATE accounts SET entity_id = %s WHERE id = "
                          "'biz'", (ent,))
        self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = 'gone'")
        write_config(self.conn, excluded_accounts=["out"])
        got = self.listing()
        self.assertTrue(got["shown"])
        rows = got["accounts"]
        self.assertEqual([(a["id"], a["state"], a["member"]) for a in rows],
                         [("chk", "unanswered", None),
                          ("card", "person", self.sam),
                          ("sav", "shared", None)])
        self.assertEqual((rows[1]["name"], rows[1]["mask"]),
                         ("Blue card", "4242"))
        # the prompt is the count of the never-answered rows
        self.assertEqual(self.c.get("/api/people").json()["open"],
                         {"accounts": 1, "card_users": 0})
        # the door refuses the three with words naming why
        for aid, words in (("biz", "belongs to a business"),
                           ("gone", "hidden"),
                           ("out", "left out of the budget")):
            r = self.answer(aid, self.alex)
            self.assertEqual(r.status_code, 409, (aid, r.text))
            self.assertIn(words, r.json()["detail"])
            self.assertEqual(_pair(self.conn, aid), (None, None))
        # a person archived since still names the account
        people.archive(self.conn, self.sam)
        people.add(self.conn, "Robin")
        self.assertEqual(self.states()["card"], ("person", self.sam))

    def test_the_account_door_after_a_relink_says_reload(self):
        real = people.lock_for_request

        def relink_meanwhile(conn):
            real(conn)
            conn.execute("UPDATE transactions SET account_id = 'chk' "
                         "WHERE account_id = 'card'")
            conn.execute("DELETE FROM accounts WHERE id = 'card'")
        for extra in ({}, {"count": False}):
            with mock.patch.object(people, "lock_for_request",
                                   side_effect=relink_meanwhile):
                r = self.answer("card", self.alex, **extra)
            self.assertEqual(r.status_code, 404, r.text)
            self.assertIn("relinked or removed — reload",
                          r.json()["detail"])
            # nothing landed: the delete above rolled back with the door
            self.assertEqual(_pair(self.conn, "card"), (None, None))

    def test_a_counted_dry_run_is_the_only_dry_run(self):
        r = self.answer("card", self.alex, dry_run=True, count=False)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("a dry run is a count", r.json()["detail"])
        r = self.answer("card", self.alex, dry_run=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["saved"], r.json()["would_move"]),
                         (False, 1))
        self.assertEqual(_pair(self.conn, "card"), (None, None))

    def test_a_setup_pick_saves_without_counting(self):
        with mock.patch.object(attribution, "shares_for",
                               side_effect=AssertionError("counted")):
            r = self.answer("card", self.alex, count=False)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()["saved"], r.json()["would_move"]),
                         (True, None))
        self.assertEqual(_pair(self.conn, "card")[0], self.alex)
        # a pick made by mistake is picked again at once
        r = self.answer("card", self.sam, count=False)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.states()["card"], ("person", self.sam))
        # counted, the reply says how many charges moved
        r = self.answer("card", self.alex)
        self.assertEqual(r.json()["would_move"], 1)


class BelowTwoTheListIsSilent(unittest.TestCase):
    def test_the_account_prompt_list_is_hidden_below_two_members(self):
        conn = make_db()
        self.addCleanup(conn.close)
        c = _client(conn)
        alex = people.add(conn, "Alex")["id"]
        self.assertEqual(c.get("/api/people/accounts").json(),
                         {"shown": False})
        self.assertNotIn("open", c.get("/api/people").json())
        for extra in ({}, {"count": False}, {"dry_run": True}):
            r = c.post("/api/accounts/card/person",
                       json={"member": alex, **extra})
            self.assertEqual(r.status_code, 409, (extra, r.text))
            self.assertIn("two people", r.json()["detail"])
        self.assertEqual(_pair(conn, "card"), (None, None))
        # a linked group answered two ways is not named by the Doctor
        from oikonome.web import doctor
        _copy(conn, "card-file")
        links.create(conn, ["card", "card-file"])
        conn.execute("UPDATE accounts SET default_member_id = %s, "
                     "default_member_set_at = now() WHERE id = 'card'",
                     (alex,))
        conn.execute("UPDATE accounts SET default_member_set_at = now() "
                     "WHERE id = 'card-file'")
        tid = conn.execute("SELECT current_setting('app.tenant_id') AS t"
                           ).fetchone()["t"]
        self.assertEqual([r for r in doctor.checks(tid) if r.get("name") ==
                          "linked accounts with different people"], [])


_EARLY = dt.datetime(2025, 3, 2, 8, 0, tzinfo=dt.timezone.utc)
_LATE = dt.datetime(2025, 6, 1, 9, 30, tzinfo=dt.timezone.utc)


class _Linked(_Household):
    """The card from its feed, and a statement file of the same card."""

    def setUp(self):
        super().setUp()
        _copy(self.conn, "card-file")
        self.f = add_txn(self.conn, TODAY - dt.timedelta(days=3), 9.0,
                         "CORNER GYM", primary="PERSONAL_CARE",
                         account="card-file")

    def store(self, acct, member, at):
        self.conn.execute("UPDATE accounts SET default_member_id = %s, "
                          "default_member_set_at = %s WHERE id = %s",
                          (member, at, acct))

    def whose(self, *tids):
        got = attribution.shares_for(self.conn, list(tids))
        return [str(got[(t, 0)].parts[0][0]) if got[(t, 0)].parts[0][0]
                else None for t in tids]

    def pairs(self):
        return [_pair(self.conn, a) for a in ("card", "card-file")]

    def doctor_rows(self, public=False):
        from oikonome.web import doctor
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        return [r for r in doctor.checks(tid, public=public)
                if r.get("name") == "linked accounts with different people"]


class AGroupsPersonComesFromEveryMember(_Linked):
    def test_a_link_group_is_listed_once_and_any_member_id_answers_it(self):
        links.create(self.conn, ["card", "card-file"])
        self.assertEqual(sorted(self.states()), ["card", "chk"])
        r = self.answer("card-file", self.alex)
        self.assertEqual(r.status_code, 200, r.text)
        # counted over the whole group: both members' charges move
        self.assertEqual(r.json()["would_move"], 2)
        self.assertEqual([p[0] for p in self.pairs()], [self.alex] * 2)
        self.assertEqual(self.states()["card"], ("person", self.alex))
        self.assertEqual(self.c.get("/api/people").json()["open"],
                         {"accounts": 1, "card_users": 0})

    def test_linking_an_answered_file_with_a_never_answered_card_keeps_its_person_in_either_order(self):
        self.store("card-file", self.sam, _EARLY)
        self.assertEqual(self.whose(self.f), [self.sam])
        for order in (["card", "card-file"], ["card-file", "card"]):
            gid = links.create(self.conn, order)
            # the file's charges keep Sam, and the card's charges — the
            # same card — read the group's one answer; nothing was copied
            self.assertEqual(self.whose(self.t, self.f), [self.sam] * 2,
                             order)
            self.assertEqual(self.pairs(), [(None, None), (self.sam, _EARLY)])
            self.assertEqual(self.states()[order[0]], ("person", self.sam))
            self.assertEqual(self.c.get("/api/people").json()["open"],
                             {"accounts": 1, "card_users": 0})
            # the door's count reads the group's person too
            r = self.answer(order[0], self.sam, dry_run=True)
            self.assertEqual(r.json()["would_move"], 0, r.text)
            links.unlink(self.conn, gid)

    def test_a_hide_unhide_reorder_failover_or_unlink_changes_nothing(self):
        self.store("card-file", self.sam, _EARLY)
        gid = links.create(self.conn, ["card", "card-file"])
        before = self.pairs()

        def same(why):
            self.assertEqual(self.whose(self.t, self.f), [self.sam] * 2, why)
            self.assertEqual(self.pairs(), before, why)
        links.reorder(self.conn, gid, ["card-file", "card"])
        same("reorder")
        links.reorder(self.conn, gid, ["card", "card-file"])
        for acct in ("card", "card-file"):
            self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                              "WHERE id = %s", (acct,))
            same(f"hide {acct}")
            self.conn.execute("UPDATE accounts SET user_removed_at = NULL "
                              "WHERE id = %s", (acct,))
            same(f"unhide {acct}")
        # the card's feed breaks and the file serves the group's charges
        self.conn.execute("INSERT INTO items (id, aggregator, "
                          "institution_name, status) VALUES ('it-file', "
                          "'csv', 'Northwind Bank', 'ok')")
        self.conn.execute("UPDATE accounts SET item_id = 'it-file' WHERE "
                          "id = 'card-file'")
        self.conn.execute("UPDATE items SET status = 'error' WHERE id = "
                          "'it1'")
        links.set_shadow_scope(self.conn)
        g = links.groups(self.conn)[0]
        self.assertEqual(next(m["account_id"] for m in g["members"]
                              if m["primary"]), "card-file")
        same("failover")
        # unlinked, each keeps its own stored answer: the card had none
        links.unlink(self.conn, gid)
        self.assertEqual(self.pairs(), before)
        self.assertEqual(self.whose(self.t, self.f), [None, self.sam])
        self.assertEqual(self.states()["card"], ("unanswered", None))
        self.assertEqual(self.states()["card-file"], ("person", self.sam))

    def test_a_group_answered_through_the_door_keeps_it_through_an_unlink(self):
        gid = links.create(self.conn, ["card", "card-file"])
        self.answer("card", self.alex)
        links.reorder(self.conn, gid, ["card-file", "card"])
        self.assertEqual(self.states(), {"card-file": ("person", self.alex),
                                         "chk": ("unanswered", None)})
        links.unlink(self.conn, gid)
        self.assertEqual(self.states(), {"card": ("person", self.alex),
                                         "card-file": ("person", self.alex),
                                         "chk": ("unanswered", None)})

    def test_two_disagreeing_members_are_asked_once_and_read_the_most_recent(self):
        self.store("card", self.sam, _EARLY)
        self.store("card-file", self.alex, _LATE)
        self.assertEqual(self.doctor_rows(), [])
        gid = links.create(self.conn, ["card", "card-file"])
        # the member answered most recently, whatever the order
        for order in (["card", "card-file"], ["card-file", "card"]):
            links.reorder(self.conn, gid, order)
            self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)
            self.assertEqual(self.states()[order[0]], ("person", self.alex))
            rows = self.doctor_rows()
            self.assertEqual(len(rows), 1, rows)
            self.assertIn("Blue card", rows[0]["detail"])
            # the public bundle's view names no account, only how many
            pub = self.doctor_rows(public=True)
            self.assertEqual(len(pub), 1, pub)
            self.assertNotIn("Blue card", pub[0]["detail"])
            self.assertIn("1 linked account group", pub[0]["detail"])
        self.assertEqual(self.c.get("/api/people").json()["open"],
                         {"accounts": 1, "card_users": 0})
        # answered once through the door, every member agrees
        r = self.answer("card-file", self.sam)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([p[0] for p in self.pairs()], [self.sam] * 2)
        self.assertEqual(self.whose(self.t, self.f), [self.sam] * 2)
        self.assertEqual(self.doctor_rows(), [])

    def test_a_disagreeing_group_the_household_does_not_count_is_not_named(self):
        self.store("card", self.sam, _EARLY)
        self.store("card-file", self.alex, _LATE)
        links.create(self.conn, ["card", "card-file"])
        ent = self.conn.execute(
            "INSERT INTO business_entity (name, structure) VALUES "
            "('Contoso Repairs', 'sole_prop') RETURNING id").fetchone()["id"]
        self.conn.execute("UPDATE accounts SET entity_id = %s WHERE id = "
                          "'card'", (ent,))
        # while one member is counted the group is still named
        self.assertEqual(len(self.doctor_rows()), 1)
        self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = 'card-file'")
        self.assertEqual(self.doctor_rows(), [])

    def test_the_old_owner_door_answers_or_clears_the_whole_group_from_any_member(self):
        links.create(self.conn, ["card", "card-file"])
        for acct in ("card-file", "card"):
            r = self.c.post(f"/api/accounts/{acct}/owner",
                            json={"owner": "Sam"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual([p[0] for p in self.pairs()], [self.sam] * 2)
            # an older client's clear on any member asks the group again
            self.c.post(f"/api/accounts/{acct}/owner", json={"owner": ""})
            self.assertEqual(self.pairs(), [(None, None)] * 2, acct)
            self.assertEqual(self.states()["card"], ("unanswered", None))
            self.assertEqual(self.whose(self.t, self.f), [None, None])

    def test_a_label_naming_the_groups_person_is_not_a_hand_edit(self):
        # the file was answered; the card the old label sits on never was
        self.store("card-file", self.sam, _EARLY)
        links.create(self.conn, ["card", "card-file"])
        self.conn.execute("UPDATE transactions SET owner_override = 'Sam' "
                          "WHERE id = %s", (self.t,))
        self.assertEqual(people.overrides_as_edits(self.conn), 0)

    def test_a_relink_between_the_check_and_the_write_says_reload(self):
        links.create(self.conn, ["card", "card-file"])
        real = people._not_eligible

        def relinked(conn, account_id, group):
            conn.execute("UPDATE transactions SET account_id = 'chk' "
                         "WHERE account_id = 'card'")
            conn.execute("DELETE FROM accounts WHERE id = 'card'")
            return real(conn, "chk", ["chk"])
        with mock.patch.object(people, "_not_eligible", side_effect=relinked):
            r = self.answer("card", self.alex, count=False)
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("relinked or removed — reload", r.json()["detail"])
        self.assertEqual(_pair(self.conn, "card-file"), (None, None))


class AGroupIsCountedWhileAnyMemberIs(_Linked):
    """Business, hidden and left out are per account: a group is listed,
    counted and answered while any member is counted."""

    def _counted_sibling(self, leave_out):
        links.create(self.conn, ["card-file", "card"])
        leave_out("card-file")
        self.assertEqual(self.states(), {"card": ("unanswered", None),
                                         "chk": ("unanswered", None)})
        self.assertEqual(self.c.get("/api/people").json()["open"],
                         {"accounts": 2, "card_users": 0})
        for acct, who in (("card-file", self.sam), ("card", self.alex)):
            r = self.answer(acct, who)
            self.assertEqual(r.status_code, 200, r.text)
            # every member is written, the one not counted too
            self.assertEqual([p[0] for p in self.pairs()], [who] * 2)
            self.assertEqual(self.states()["card"], ("person", who))
            self.assertEqual(self.whose(self.t), [who])

    def test_a_group_whose_first_member_is_left_out_is_answered_through_its_counted_one(self):
        self._counted_sibling(
            lambda a: write_config(self.conn, excluded_accounts=[a]))

    def test_a_group_whose_first_member_is_a_business_is_answered_through_its_personal_one(self):
        ent = self.conn.execute(
            "INSERT INTO business_entity (name, structure) VALUES "
            "('Contoso Repairs', 'sole_prop') RETURNING id").fetchone()["id"]
        self._counted_sibling(lambda a: self.conn.execute(
            "UPDATE accounts SET entity_id = %s WHERE id = %s", (ent, a)))

    def test_a_group_with_no_counted_member_is_refused_with_words(self):
        links.create(self.conn, ["card", "card-file"])
        self.conn.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = 'card'")
        write_config(self.conn, excluded_accounts=["card-file"])
        self.assertEqual(sorted(self.states()), ["chk"])
        for acct, words in (("card", "hidden"),
                            ("card-file", "left out of the budget")):
            r = self.answer(acct, self.alex)
            self.assertEqual(r.status_code, 409, r.text)
            self.assertIn(words, r.json()["detail"])
        self.assertEqual(self.pairs(), [(None, None)] * 2)


class ALinkChangesUnderThePeopleLock(_Linked):
    def test_a_link_is_made_and_undone_under_the_people_lock(self):
        real = people.lock_for_request
        seen = []

        def watch(conn):
            real(conn)
            seen.append(conn.execute("SELECT count(*) AS n FROM "
                                     "account_links").fetchone()["n"])
        with mock.patch.object(people, "lock_for_request", side_effect=watch):
            gid = links.create(self.conn, ["card", "card-file"])
            links.unlink(self.conn, gid)
        # taken before the link rows were written, and before they went
        self.assertEqual(seen, [0, 2])


class OldLabelsFillOnlyAnUnansweredGroup(_Linked):
    def label(self, acct, owner):
        self.conn.execute("UPDATE accounts SET owner = %s WHERE id = %s",
                          (owner, acct))

    def test_a_label_never_changes_a_group_answered_here(self):
        self.store("card", self.alex, _EARLY)
        links.create(self.conn, ["card", "card-file"])
        self.label("card-file", "Sam")
        people.from_owner_labels(self.conn)
        self.assertEqual(self.pairs(), [(self.alex, _EARLY), (None, None)])
        self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)

    def test_a_restore_of_an_archive_without_people_keeps_the_groups_person(self):
        import io
        import zipfile
        from oikonome.sync import export, restore
        self.store("card", self.alex, _EARLY)
        links.create(self.conn, ["card", "card-file"])
        self.label("card-file", "Sam")
        full = export.build_zip(self.conn)
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(full)) as src, \
                zipfile.ZipFile(buf, "w") as dst:
            for n in src.namelist():
                if n != "household_members.csv":
                    dst.writestr(n, src.read(n))
        restore.restore_zip(self.conn, buf.getvalue())
        self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)
        self.assertEqual(_pair(self.conn, "card-file"), (None, None))

    def test_labels_that_disagree_leave_the_group_to_be_asked(self):
        links.create(self.conn, ["card", "card-file"])
        self.label("card", "Alex")
        self.label("card-file", "Sam")
        people.from_owner_labels(self.conn)
        self.assertEqual(self.pairs(), [(None, None)] * 2)
        self.assertEqual(self.states()["card"], ("unanswered", None))

    def test_labels_that_agree_answer_the_group_older_than_any_answer(self):
        self.label("card", "Sam")
        self.label("card-file", "Sam")
        people.from_owner_labels(self.conn)
        self.assertEqual(self.pairs(), [(self.sam, people.LABEL_STAMP)] * 2)
        # linked later with an account a person answered, the person's
        # answer is the most recent and reads
        self.store("card", self.alex, _EARLY)
        links.create(self.conn, ["card", "card-file"])
        self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)

    def test_a_restore_converts_old_labels_after_its_links_land(self):
        from oikonome.sync import landers
        names = [x if isinstance(x, str) else x.name for x in landers.ORDER]
        self.assertGreater(names.index("people_from_labels"),
                           names.index("account_links"))
        self.assertGreater(names.index("people_from_labels"),
                           names.index("account_answers"))


class ARestoreBringsAGroupAsItWas(_Linked):
    def test_a_restore_filling_a_never_answered_group_writes_each_member_its_own(self):
        from oikonome.sync import landers
        links.create(self.conn, ["card", "card-file"])
        ctx = landers.Ctx.__new__(landers.Ctx)
        ctx.notes = []
        ctx.account_pairs = {
            "card-file": {"default_member_id": self.alex,
                          "default_member_set_at": _LATE},
            "card": {"default_member_id": None,
                     "default_member_set_at": None}}
        landers._fill_never_answered(self.conn, ctx, {})
        self.assertEqual(self.pairs(), [(None, None), (self.alex, _LATE)])
        self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)
        self.assertEqual(ctx.notes,
                         ["1 account took its person from the backup"])

    def test_a_restore_fills_nothing_in_a_group_answered_here(self):
        from oikonome.sync import landers
        self.store("card", self.sam, _EARLY)
        links.create(self.conn, ["card", "card-file"])
        ctx = landers.Ctx.__new__(landers.Ctx)
        ctx.notes = []
        ctx.account_pairs = {"card-file": {"default_member_id": self.alex,
                                           "default_member_set_at": _LATE}}
        landers._fill_never_answered(self.conn, ctx, {})
        self.assertEqual(self.pairs(), [(self.sam, _EARLY), (None, None)])
        self.assertEqual(self.whose(self.t, self.f), [self.sam] * 2)

    def test_a_restore_bringing_a_group_reads_its_answer(self):
        from oikonome.sync import export, restore
        gid = "9e0c1d2a-0000-4000-8000-000000000002"
        self.conn.execute("INSERT INTO account_links (group_id, account_id, "
                          "home_rank) VALUES (%s, 'card', 0), (%s, "
                          "'card-file', 1)", (gid, gid))
        self.store("card-file", self.alex, _LATE)
        data = export.build_zip(self.conn)
        # here the link went with a connection made again since (accounts
        # unlinked on the same one stay apart) and the file was cleared by
        # an older client
        self.conn.execute("UPDATE items SET linked_at = linked_at"
                          " + interval '1 day'")
        self.conn.execute("DELETE FROM account_links")
        self.conn.execute("UPDATE accounts SET default_member_id = NULL, "
                          "default_member_set_at = NULL")
        restore.restore_zip(self.conn, data)
        self.assertEqual(self.pairs(), [(None, None), (self.alex, _LATE)])
        self.assertEqual(self.whose(self.t, self.f), [self.alex] * 2)
        self.assertEqual(self.states()["card"], ("person", self.alex))
        # a group answered here keeps its answer: nothing is filled
        self.conn.execute("DELETE FROM account_links")
        self.store("card-file", None, None)
        self.store("card", self.sam, _EARLY)
        restore.restore_zip(self.conn, data)
        self.assertEqual(self.pairs(), [(self.sam, _EARLY), (None, None)])
        self.assertEqual(self.whose(self.t, self.f), [self.sam] * 2)


class TheSetupStartsWithTheSecondPerson(unittest.TestCase):
    def test_adding_the_second_member_starts_the_setup(self):
        conn = make_db()
        self.addCleanup(conn.close)
        c = _client(conn)
        got = [c.post("/api/people", json={"name": n}).json()
               for n in ("Alex", "Sam", "Robin")]
        self.assertEqual([g["setup"] for g in got], [False, True, False])
        # down to one active person, the next add makes the second again
        for g in got[1:]:
            people.archive(conn, g["person"]["id"])
        kim = c.post("/api/people", json={"name": "Kim"}).json()
        self.assertTrue(kim["setup"])
        # bringing a person back to make the second active one opens it too
        people.archive(conn, kim["person"]["id"])
        back = c.post("/api/people/" + got[1]["person"]["id"] + "/un"
                      "archive").json()
        self.assertTrue(back["setup"], back)
        # an edit's reply never opens it
        self.assertFalse(c.post(f"/api/people/{got[0]['person']['id']}",
                                json={"colour": "#123456"}
                                ).json().get("setup", False))

    def test_a_skipped_setup_step_leaves_its_prompts_listed(self):
        conn = make_db()
        self.addCleanup(conn.close)
        c = _client(conn)
        c.post("/api/people", json={"name": "Alex"})
        self.assertTrue(c.post("/api/people", json={"name": "Sam"}
                               ).json()["setup"])
        # skipped: nothing written, so the line and the list still ask
        self.assertEqual(c.get("/api/people").json()["open"],
                         {"accounts": 2, "card_users": 0})
        self.assertEqual([a["state"] for a in c.get(
            "/api/people/accounts").json()["accounts"]],
            ["unanswered", "unanswered"])
        # Shared on purpose is an answer: never offered again
        for acct in ("card", "chk"):
            c.post(f"/api/accounts/{acct}/person",
                   json={"member": "shared", "count": False})
        self.assertEqual(c.get("/api/people").json()["open"],
                         {"accounts": 0, "card_users": 0})

    def test_members_made_from_old_labels_are_offered_the_setup(self):
        conn = make_db()
        self.addCleanup(conn.close)
        c = _client(conn)
        conn.execute("UPDATE accounts SET owner = 'Alex' WHERE id = 'chk'")
        conn.execute("INSERT INTO accounts (id, item_id, name, type, owner) "
                     "VALUES ('c2', 'it1', 'Green card', 'credit', 'Sam')")
        # two people with no add, so no add reply opened the setup
        self.assertEqual(people.from_owner_labels(conn), 2)
        got = c.get("/api/people").json()
        self.assertTrue(got["shown"])
        self.assertEqual(got["open"], {"accounts": 1, "card_users": 0})
        self.assertEqual([(a["id"], a["state"]) for a in c.get(
            "/api/people/accounts").json()["accounts"]][0],
            ("card", "unanswered"))


class ThePairTravels(unittest.TestCase):
    def test_every_accounts_column_is_copied_on_a_move(self):
        from oikonome.sync import adopt
        conn = make_db()
        self.addCleanup(conn.close)
        alex = people.add(conn, "Alex")["id"]
        ent = conn.execute(
            "INSERT INTO business_entity (name, structure) VALUES "
            "('Contoso Repairs', 'sole_prop') RETURNING id").fetchone()["id"]
        # every column the move does not own is given a value, so one the
        # copy leaves out reads back different
        own = {"tenant_id", "id", "item_id", "updated_at"}
        fill = {"text": "'x'", "boolean": "true",
                "double precision": "1.5", "jsonb": "'{\"k\": 1}'",
                "timestamp with time zone": "now() - interval '3 days'"}
        sets = []
        for r in conn.execute(
                "SELECT column_name, data_type FROM information_schema."
                "columns WHERE table_name = 'accounts' AND table_schema = "
                "current_schema() ORDER BY ordinal_position"):
            col, kind = r["column_name"], r["data_type"]
            if col in own:
                continue
            if col == "entity_id":
                sets.append(f"{col} = '{ent}'")
            elif col == "default_member_id":
                sets.append(f"{col} = '{alex}'")
            else:
                self.assertIn(kind, fill, f"accounts.{col} ({kind}): give "
                              "the test a value for it")
                sets.append(f"{col} = {fill[kind]}")
        conn.execute(f"UPDATE accounts SET {', '.join(sets)} "
                     "WHERE id = 'card'")
        before = dict(conn.execute("SELECT * FROM accounts WHERE id = "
                                   "'card'").fetchone())
        self.assertTrue(adopt._rewrite_account_id(conn, "card", "card-new",
                                                  "it1"))
        after = dict(conn.execute("SELECT * FROM accounts WHERE id = "
                                  "'card-new'").fetchone())
        for col in before:
            if col not in own:
                self.assertEqual(after[col], before[col], col)

    def test_a_merged_restore_fills_a_never_answered_account_with_both_columns(self):
        from oikonome.sync import adopt
        c = make_db()
        self.addCleanup(c.close)
        alex = people.add(c, "Alex")["id"]
        people.add(c, "Sam")
        c.execute("INSERT INTO items (id, aggregator, institution_id, "
                  "institution_name, status, access_token, "
                  "tx_update_status) VALUES ('old-it', 'plaid', 'ins_x', "
                  "'Northwind Bank', 'restored', NULL, "
                  "'HISTORICAL_UPDATE_COMPLETE'), ('new-it', 'plaid', "
                  "'ins_x', 'Northwind Bank', 'ok', 'tok', "
                  "'HISTORICAL_UPDATE_COMPLETE')")
        for aid, iid in (("old-c", "old-it"), ("live-c", "new-it")):
            c.execute("INSERT INTO accounts (id, item_id, name, type, mask, "
                      "raw) VALUES (%s, %s, 'Blue card', 'credit', '4242', "
                      "%s)", (aid, iid, jsonb({"account_id": aid,
                                               "type": "credit"})))
        add_txn(c, "2024-03-01", 8.0, "CORNER GYM", account="old-c")
        add_txn(c, TODAY, 6.0, "CONTOSO MARKET", account="live-c")
        stamp = dt.datetime(2025, 6, 1, 9, 30, tzinfo=dt.timezone.utc)
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = %s WHERE id = 'old-c'",
                  (alex, stamp))
        adopt.merge_restored_onto_live(c, ["old-c"])
        self.assertEqual(_pair(c, "live-c"), (alex, stamp))


class ARestoreKeepsWhatIsAnswered(unittest.TestCase):
    def _restore(self, conn, data):
        from oikonome.sync import restore
        return restore.restore_zip(conn, data)

    def _household(self):
        from oikonome.sync import export
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        add_txn(conn, TODAY, 37.0, "CORNER GYM", account="card")
        alex = people.add(conn, "Alex")["id"]
        sam = people.add(conn, "Sam")["id"]
        stamp = dt.datetime(2025, 6, 1, 9, 30, tzinfo=dt.timezone.utc)
        conn.execute("UPDATE accounts SET default_member_id = %s, "
                     "default_member_set_at = %s WHERE id = 'card'",
                     (sam, stamp))
        return conn, export.build_zip(conn), alex, sam, stamp

    def test_a_same_id_restore_fills_a_never_answered_account(self):
        conn, data, _alex, sam, stamp = self._household()
        # an old client's clear: never answered again
        conn.execute("UPDATE accounts SET default_member_id = NULL, "
                     "default_member_set_at = NULL WHERE id = 'card'")
        out = self._restore(conn, data)
        self.assertEqual(_pair(conn, "card"), (sam, stamp))
        self.assertIn("1 account took its person from the backup",
                      " · ".join(str(n) for n in out.get("_notes", [])))

    def test_a_merged_restore_keeps_a_live_shared_on_purpose_answer(self):
        conn, data, alex, _sam, _stamp = self._household()
        conn.execute("UPDATE accounts SET default_member_id = NULL, "
                     "default_member_set_at = now() WHERE id = 'card'")
        held = _pair(conn, "card")
        conn.execute("UPDATE accounts SET default_member_id = %s, "
                     "default_member_set_at = now() WHERE id = 'chk'",
                     (alex,))
        held_chk = _pair(conn, "chk")
        self._restore(conn, data)
        self.assertEqual(_pair(conn, "card"), held)
        self.assertEqual(_pair(conn, "chk"), held_chk)


if __name__ == "__main__":
    unittest.main()
