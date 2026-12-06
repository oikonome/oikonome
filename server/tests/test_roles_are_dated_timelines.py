"""Each tax role (primary earner, spouse) is a dated timeline, changed by
one operation: "from this day, the holder is this person" (or no one),
plus re-dating a move and swapping the two roles
(specs/person-attribution.md, "Roles").

A request's steps are applied to a working copy, normalised once and
judged once on what it leaves: one person never holds both roles on a
day, an archived person keeps or lengthens a period but is given no new
one, no move starts after the household's today, and a page that was
shown an older version of a role is refused. The older two-role body
keeps working. A restore decides each role whole.
"""

from __future__ import annotations

import datetime as dt
import io
import random
import threading
import time
import unittest
import uuid
import zipfile
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import people
from oikonome.sync import export, restore

from .util import _ensure_db, make_db, write_config

D = dt.date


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


def _rows(conn, role):
    return [(r["since"], str(r["member_id"]) if r["member_id"] else None)
            for r in conn.execute(
                "SELECT since, member_id FROM member_roles WHERE role = %s "
                "ORDER BY since NULLS FIRST", (role,))]


def _put(conn, role, *periods):
    """Store a timeline as a restore could bring it: [(since, member)]."""
    for since, member in periods:
        conn.execute("INSERT INTO member_roles (role, member_id, since) "
                     "VALUES (%s, %s, %s)", (role, member, since))


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.c = _client(self.conn)
        self.alex = people.add(self.conn, "Alex")["id"]
        self.sam = people.add(self.conn, "Sam")["id"]

    def listing(self):
        return self.c.get("/api/people").json()

    def seen(self, role):
        return self.listing()["role_version"][role]

    def post(self, **body):
        return self.c.post("/api/people/roles", json=body)

    def step(self, role, member, frm=None, *, dry_run=False, seen=None):
        body = {"role": role, "member": member,
                "seen": seen or self.seen(role)}
        if frm is not None:
            body["from"] = frm
        if dry_run:
            body["dry_run"] = True
        return self.post(**body)

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def lines(self, role, reply=None):
        reply = reply or self.listing()
        return [(p["from"], p["member"])
                for p in reply["role_timeline"][role]]

    def refused_as_archived(self, r, name):
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["detail"], people.archived_words(name))


class OneOperation(_Household):
    def test_a_wrong_role_pick_is_corrected_with_its_dry_run(self):
        self.ok(self.step("primary", self.alex))
        before = _rows(self.conn, "primary")
        dry = self.ok(self.step("primary", self.sam, dry_run=True))
        self.assertIs(dry["saved"], False)
        self.assertEqual(dry["would_move"], 0)
        self.assertEqual(_rows(self.conn, "primary"), before)
        got = self.ok(self.step("primary", self.sam))
        # the period's holder changes and its dates do not
        self.assertEqual(self.lines("primary", got), [("start", self.sam)])
        self.assertEqual(got["roles"]["primary"], self.sam)

    def test_a_role_is_cleared_to_no_one_and_asked_again(self):
        self.ok(self.step("spouse", self.sam))
        got = self.ok(self.step("spouse", None))
        self.assertEqual(got["role_timeline"]["spouse"], [])
        self.assertNotIn("spouse", got["roles_set"])
        self.assertEqual(got["role_version"]["spouse"], "none")
        self.assertEqual(_rows(self.conn, "spouse"), [])
        # with a move, the current period becomes no one and the earlier
        # holder keeps theirs
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 7, 1), self.sam))
        got = self.ok(self.step("primary", "none"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-07-01", None)])
        self.assertIsNone(got["roles"]["primary"])
        self.assertIn("primary", got["roles_set"])

    def test_correcting_back_to_the_earlier_holder_removes_the_move(self):
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 7, 1), self.sam))
        got = self.ok(self.step("primary", self.alex))
        self.assertEqual(self.lines("primary", got), [("start", self.alex)])
        # "Remove this move": the move's own date, the line before's member
        _put(self.conn, "spouse", (None, self.sam),
             (D(2025, 3, 1), self.alex), (D(2025, 9, 1), None))
        self.ok(self.step("primary", None))
        got = self.ok(self.step("spouse", self.sam, "2025-03-01"))
        self.assertEqual(self.lines("spouse", got),
                         [("start", self.sam), ("2025-09-01", None)])

    def test_a_move_between_two_moves_splits_only_its_period(self):
        robin = people.add(self.conn, "Robin")["id"]
        lee = people.add(self.conn, "Lee")["id"]
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 1, 1), self.sam), (D(2025, 9, 1), robin))
        got = self.ok(self.step("primary", lee, "2025-05-01"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-01-01", self.sam),
                          ("2025-05-01", lee), ("2025-09-01", robin)])

    def test_changing_a_moves_date_keeps_the_move_after_it(self):
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 3, 1), self.sam), (D(2025, 9, 1), self.alex))
        got = self.ok(self.post(role="primary", seen=self.seen("primary"),
                                **{"from": "2025-03-01"}, to="2025-02-01"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-02-01", self.sam),
                          ("2025-09-01", self.alex)])
        got = self.ok(self.post(role="primary", seen=self.seen("primary"),
                                **{"from": "2025-09-01"}, to="2025-08-01"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-02-01", self.sam),
                          ("2025-08-01", self.alex)])
        # a move to no one re-dates the same way
        _put(self.conn, "spouse", (None, self.sam), (D(2025, 4, 1), None))
        self.ok(self.step("primary", None, "2025-02-01"))
        got = self.ok(self.post(role="spouse", seen=self.seen("spouse"),
                                **{"from": "2025-04-01"}, to="2025-05-01"))
        self.assertEqual(self.lines("spouse", got),
                         [("start", self.sam), ("2025-05-01", None)])

    def test_a_new_date_past_a_neighbouring_move_is_refused_with_words(self):
        robin = people.add(self.conn, "Robin")["id"]
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 3, 1), self.sam), (D(2025, 6, 1), robin),
             (D(2025, 9, 1), self.alex))
        before = _rows(self.conn, "primary")
        seen = self.seen("primary")
        r = self.post(role="primary", seen=seen, **{"from": "2025-06-01"},
                      to="2025-10-01")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"],
                         "The new date must fall between 03/01/2025 and "
                         "09/01/2025 — the moves either side")
        r = self.post(role="primary", seen=seen, **{"from": "2025-03-01"},
                      to="2025-06-01")
        self.assertEqual(r.json()["detail"],
                         "The new date must fall before 06/01/2025 — the "
                         "move after it")
        r = self.post(role="primary", seen=seen, **{"from": "2025-09-01"},
                      to="2025-06-01")
        self.assertEqual(r.json()["detail"],
                         "The new date must fall after 06/01/2025 — the "
                         "move before it")
        r = self.post(role="primary", seen=seen, **{"from": "2025-07-04"},
                      to="2025-07-05")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("not there any more", r.json()["detail"])
        r = self.post(role="primary", seen=seen, member=self.sam,
                      **{"from": "2025-06-01"}, to="2025-07-01")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(_rows(self.conn, "primary"), before)

    def test_a_role_first_set_from_a_date_can_be_pulled_back_to_the_start(self):
        got = self.ok(self.step("primary", self.alex, "2025-04-01"))
        # the never-set part is a line of its own
        self.assertEqual(self.lines("primary", got),
                         [("start", None), ("2025-04-01", self.alex)])
        self.assertEqual(_rows(self.conn, "primary"),
                         [(D(2025, 4, 1), self.alex)])
        got = self.ok(self.step("primary", self.alex, "start"))
        self.assertEqual(self.lines("primary", got), [("start", self.alex)])
        self.assertEqual(_rows(self.conn, "primary"), [(None, self.alex)])

    def test_a_move_dated_after_the_households_today_is_refused(self):
        # the household's day, not the server's: a household ahead of the
        # server may start a move on its own today
        server_today = dt.date.today()
        ahead = server_today + dt.timedelta(days=2)
        with mock.patch("oikonome.localtime.household_day",
                        return_value=ahead):
            self.ok(self.step("primary", self.alex, ahead.isoformat()))
            r = self.step("spouse", self.sam,
                          (ahead + dt.timedelta(days=1)).isoformat())
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(r.json()["detail"],
                             "A move can start today at the latest — pick "
                             "today or an earlier date")
            r = self.post(role="primary", seen=self.seen("primary"),
                          **{"from": ahead.isoformat()},
                          to=(ahead + dt.timedelta(days=5)).isoformat())
            self.assertEqual(r.status_code, 400, r.text)
            self.assertIn("today at the latest", r.json()["detail"])
        self.assertEqual(_rows(self.conn, "spouse"), [])
        # a later period a restore brought can still be changed
        later = server_today + dt.timedelta(days=30)
        _put(self.conn, "spouse", (None, self.sam), (later, None))
        got = self.ok(self.step("spouse", self.sam, later.isoformat()))
        self.assertEqual(self.lines("spouse", got), [("start", self.sam)])

    def test_saving_one_role_leaves_the_other(self):
        _put(self.conn, "spouse", (None, self.sam), (D(2025, 6, 1), None))
        stamps = self.conn.execute(
            "SELECT id, set_at FROM member_roles WHERE role = 'spouse' "
            "ORDER BY id").fetchall()
        self.ok(self.step("primary", self.alex))
        self.ok(self.step("primary", None))
        self.ok(self.step("primary", self.alex, "2025-08-01"))
        self.assertEqual(self.conn.execute(
            "SELECT id, set_at FROM member_roles WHERE role = 'spouse' "
            "ORDER BY id").fetchall(), stamps)


class OneRequestIsJudgedOnce(_Household):
    def test_one_request_is_normalised_once(self):
        # steps that pass through a repeat of a neighbour must not lose a
        # later move: normal form is applied to the copy the request
        # leaves, never between its steps
        _put(self.conn, "primary", (None, self.alex))
        people.change_roles(self.conn, [
            people.assign("primary", self.alex, D(2025, 9, 1)),
            people.assign("primary", self.sam, D(2025, 7, 1))],
            seen={"primary": people.version(_rows(self.conn, "primary"))})
        self.assertEqual(_rows(self.conn, "primary"),
                         [(None, self.alex), (D(2025, 7, 1), self.sam),
                          (D(2025, 9, 1), self.alex)])
        # and a pair that is legal only as a whole (a swap of two
        # holders, step by step) is judged on the pair it leaves
        self.conn.execute("DELETE FROM member_roles")
        _put(self.conn, "primary", (None, self.alex))
        _put(self.conn, "spouse", (None, self.sam))
        people.change_roles(self.conn, [
            people.assign("primary", self.sam, "start"),
            people.assign("spouse", self.alex, "start")])
        self.assertEqual(_rows(self.conn, "spouse"), [(None, self.alex)])

    def test_stored_timelines_are_always_in_normal_form(self):
        robin = people.add(self.conn, "Robin")["id"]
        who = [self.alex, self.sam, robin, None]
        days = [None, "start"] + [D(2025, m, 1) for m in (2, 4, 6, 8)]
        rnd = random.Random(20251)
        refused = landed = 0
        for _ in range(150):
            steps = []
            for _ in range(rnd.randint(1, 3)):
                role = rnd.choice(people.ROLES)
                held = [s for s, _m in _rows(self.conn, role) if s]
                if held and rnd.random() < 0.25:
                    frm = rnd.choice(held)
                    steps.append(people.redate(
                        role, frm, frm + dt.timedelta(
                            days=rnd.randint(-40, 40))))
                else:
                    steps.append(people.assign(role, rnd.choice(who),
                                               rnd.choice(days)))
            try:
                people.change_roles(self.conn, steps)
                landed += 1
            except people.PeopleError:
                refused += 1
            lines = {r: _rows(self.conn, r) for r in people.ROLES}
            for r, rows in lines.items():
                self.assertEqual(rows, people.normal(rows), (steps, rows))
            self.assertFalse(people.both_on_a_day(lines["primary"],
                                                  lines["spouse"]), steps)
        self.assertTrue(landed and refused, (landed, refused))

    def test_one_person_cannot_hold_both_roles_on_any_day(self):
        self.ok(self.step("primary", self.alex))
        r = self.step("spouse", self.alex)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(
            r.json()["detail"],
            "Alex is the primary earner — one person cannot be both. Use "
            "“Swap primary and spouse…”, or set the spouse to no one first")
        self.ok(self.step("spouse", self.sam))
        r = self.step("spouse", self.alex, "2025-07-01")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(
            r.json()["detail"],
            "Alex is the primary earner from 07/01/2025 — one person cannot "
            "be both. Use “Swap primary and spouse…” from 07/01/2025, or "
            "set the spouse to no one from 07/01/2025 first")
        self.assertEqual(_rows(self.conn, "spouse"), [(None, self.sam)])
        # the way the words name saves, step by step
        self.ok(self.step("spouse", None, "2025-07-01"))
        self.ok(self.step("primary", self.sam, "2025-07-01"))
        got = self.ok(self.step("spouse", self.alex, "2025-07-01"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-07-01", self.sam)])
        self.assertEqual(self.lines("spouse", got),
                         [("start", self.sam), ("2025-07-01", self.alex)])


class Archived(_Household):
    def test_an_archived_holder_is_shown_and_kept(self):
        self.ok(self.step("primary", self.alex))
        self.ok(self.c.post(f"/api/people/{self.alex}/archive"))
        got = self.ok(self.step("spouse", self.sam))
        self.assertEqual(got["roles"], {"primary": self.alex,
                                        "spouse": self.sam})
        self.assertEqual(got["role_timeline"]["primary"],
                         [{"from": "start", "member": self.alex,
                           "archived": True}])
        self.assertIn(self.alex, [p["id"] for p in got["people"]])

    def test_a_move_after_an_archived_holder_is_removed_and_redated(self):
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 6, 1), self.sam))
        self.ok(self.c.post(f"/api/people/{self.alex}/archive"))
        # re-dated either way: the archived holder's period lengthens or
        # shortens, and is never a new one
        seen = self.seen("primary")
        got = self.ok(self.post(role="primary", seen=seen,
                                **{"from": "2025-06-01"}, to="2025-07-01"))
        got = self.ok(self.post(role="primary",
                                seen=got["role_version"]["primary"],
                                **{"from": "2025-07-01"}, to="2025-05-01"))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-05-01", self.sam)])
        # "Remove this move" gives the archived holder every day again
        got = self.ok(self.step("primary", self.alex, "2025-05-01"))
        self.assertEqual(self.lines("primary", got), [("start", self.alex)])

    def test_an_archived_holder_is_never_given_a_new_period(self):
        robin = people.add(self.conn, "Robin")["id"]
        _put(self.conn, "primary", (None, self.alex),
             (D(2025, 3, 1), self.sam), (D(2025, 6, 1), robin))
        self.ok(self.c.post(f"/api/people/{self.alex}/archive"))
        before = {r: _rows(self.conn, r) for r in people.ROLES}
        for role, frm in (("primary", "2025-06-01"),
                          ("primary", "2025-09-01"), ("spouse", None)):
            self.refused_as_archived(self.step(role, self.alex, frm),
                                     "Alex")
        self.assertEqual({r: _rows(self.conn, r) for r in people.ROLES},
                         before)

    def test_a_first_move_of_an_archived_holder_is_pulled_back_to_the_start(self):
        _put(self.conn, "primary", (D(2025, 4, 1), self.alex))
        self.ok(self.c.post(f"/api/people/{self.alex}/archive"))
        got = self.ok(self.step("primary", self.alex, "start"))
        self.assertEqual(self.lines("primary", got), [("start", self.alex)])


class Swap(_Household):
    def test_a_reversed_setup_pick_is_swapped_in_one_action(self):
        self.ok(self.step("primary", self.alex, seen="none"))
        self.ok(self.step("spouse", self.sam, seen="none"))
        v = self.listing()["role_version"]
        got = self.ok(self.post(swap_from="start", seen_primary=v["primary"],
                                seen_spouse=v["spouse"]))
        self.assertEqual(got["roles"], {"primary": self.sam,
                                        "spouse": self.alex})
        self.assertEqual(self.lines("primary", got), [("start", self.sam)])

    def test_a_reversed_pick_from_a_date_is_swapped_in_one_action(self):
        self.ok(self.step("primary", self.alex))
        self.ok(self.step("spouse", self.sam))
        v = self.listing()["role_version"]
        got = self.ok(self.post(swap_from="2025-07-01",
                                seen_primary=v["primary"],
                                seen_spouse=v["spouse"]))
        self.assertEqual(self.lines("primary", got),
                         [("start", self.alex), ("2025-07-01", self.sam)])
        self.assertEqual(self.lines("spouse", got),
                         [("start", self.sam), ("2025-07-01", self.alex)])
        v = got["role_version"]
        r = self.post(swap_from="2025-05-01", seen_primary=v["primary"],
                      seen_spouse=v["spouse"])
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"],
                         "Swap from a date works after the last move — "
                         "change the later moves first")
        r = self.post(swap_from="2025-07-01", seen_primary=v["primary"])
        self.assertEqual(r.status_code, 400, r.text)


class TheDoorsContract(_Household):
    def test_the_old_two_role_body_still_sets_clears_and_swaps(self):
        got = self.ok(self.post(primary=self.alex, spouse=self.sam))
        self.assertEqual(got["roles"], {"primary": self.alex,
                                        "spouse": self.sam})
        got = self.ok(self.post(primary=self.sam, spouse=self.alex))
        self.assertEqual(got["roles"], {"primary": self.sam,
                                        "spouse": self.alex})
        got = self.ok(self.post(spouse=None))
        self.assertEqual(got["roles"], {"primary": self.sam,
                                        "spouse": None})
        r = self.post(primary=self.alex, spouse=self.alex)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("one person cannot be both", r.json()["detail"])
        # an archived holder the old select cannot show, posted back as
        # it is, writes nothing
        self.ok(self.c.post(f"/api/people/{self.sam}/archive"))
        before = self.conn.execute(
            "SELECT id, set_at FROM member_roles ORDER BY id").fetchall()
        self.ok(self.post(primary=self.sam, spouse=None))
        self.assertEqual(self.conn.execute(
            "SELECT id, set_at FROM member_roles ORDER BY id").fetchall(),
            before)
        # on a dated timeline it changes the period holding today
        robin = people.add(self.conn, "Robin")["id"]
        _put(self.conn, "spouse", (None, self.alex),
             (D(2025, 7, 1), robin))
        got = self.ok(self.post(spouse=self.alex))
        self.assertEqual(self.lines("spouse", got), [("start", self.alex)])

    def test_a_stale_two_role_body_never_undoes_a_dated_move(self):
        # an older page taps one role and posts the other as it last read
        # it; when both differ from today's holders and a role it would
        # change has a dated move, what it read is stale
        robin = people.add(self.conn, "Robin")["id"]
        self.ok(self.post(primary=self.alex, spouse=self.sam))
        self.ok(self.step("spouse", robin, "2025-06-01"))
        dated = [(None, self.sam), (D(2025, 6, 1), robin)]
        r = self.post(primary=None, spouse=self.sam)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["detail"],
                         "The roles changed meanwhile — reload")
        self.assertEqual(_rows(self.conn, "spouse"), dated)
        self.assertEqual(_rows(self.conn, "primary"), [(None, self.alex)])
        # the same tap on what the page reads after a reload is saved
        got = self.ok(self.post(primary=None, spouse=robin))
        self.assertEqual(got["roles"], {"primary": None, "spouse": robin})
        self.assertEqual(_rows(self.conn, "spouse"), dated)

    def test_the_two_role_body_of_an_older_page_is_answered_as_it_reads(
            self):
        # an older page always posts both roles — the one tapped and the
        # other as it holds it, null for no one — and reads the people,
        # today's holders and the palette back from the reply
        got = self.ok(self.post(primary=self.alex, spouse=None))
        self.assertEqual(got["roles"], {"primary": self.alex,
                                        "spouse": None})
        got = self.ok(self.post(primary=self.alex, spouse=self.sam))
        self.assertEqual(got["roles"], {"primary": self.alex,
                                        "spouse": self.sam})
        for key in ("ok", "people", "shown", "palette", "bounds"):
            self.assertIn(key, got)
        # on a household with a dated move, one tap still changes the role
        # tapped and leaves the other role's periods alone
        robin = people.add(self.conn, "Robin")["id"]
        self.ok(self.step("spouse", robin, "2025-06-01"))
        got = self.ok(self.post(primary=None, spouse=robin))
        self.assertEqual(got["roles"], {"primary": None, "spouse": robin})
        self.assertEqual(_rows(self.conn, "spouse"),
                         [(None, self.sam), (D(2025, 6, 1), robin)])
        got = self.ok(self.post(primary=None, spouse=self.sam))
        self.assertEqual(self.lines("spouse", got), [("start", self.sam)])
        # "— no one —" arrives as null and clears the role
        got = self.ok(self.post(primary=None, spouse=None))
        self.assertEqual(got["roles"], {"primary": None, "spouse": None})

    def test_a_body_that_names_no_role_is_refused(self):
        r = self.c.post("/api/people/roles", json={
            "member": self.alex, "from": "start", "seen": "none"})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(_rows(self.conn, "primary"), [])

    def test_one_person_posted_for_two_empty_roles_is_not_called_a_holder(
            self):
        r = self.post(primary=self.alex, spouse=self.alex)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("one person cannot be both", r.json()["detail"])
        self.assertNotIn("Alex is the", r.json()["detail"])

        stale = self.seen("primary")
        self.ok(self.step("primary", self.alex, seen=stale))
        r = self.step("primary", self.sam, seen=stale)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["detail"],
                         "The primary earner changed meanwhile — reload")
        self.assertEqual(_rows(self.conn, "primary"), [(None, self.alex)])
        # the setup asks only about an empty role: a role set meanwhile is
        # never overwritten
        r = self.step("primary", self.sam, seen="none")
        self.assertEqual(r.status_code, 409, r.text)

    def test_a_second_role_post_before_the_refetch_is_not_refused(self):
        got = self.ok(self.step("primary", self.alex, seen="none"))
        got = self.ok(self.step("primary", self.sam, "2025-07-01",
                                seen=got["role_version"]["primary"]))
        self.ok(self.step("primary", self.alex, "2025-09-01",
                          seen=got["role_version"]["primary"]))

    def test_a_role_step_without_seen_is_refused(self):
        for body in ({"role": "primary", "member": self.alex},
                     {"role": "primary", "from": "2025-01-01",
                      "to": "2025-02-01"},
                     {"swap_from": "start"}):
            r = self.post(**body)
            self.assertEqual(r.status_code, 400, (body, r.text))
            self.assertEqual(r.json()["detail"],
                             "Reload — this change does not say which "
                             "version of the role it was made on")
        self.assertEqual(_rows(self.conn, "primary"), [])

    def test_two_first_role_moves_at_once_land_one(self):
        tid = _tid(self.conn)
        holder = tenancy.tenant_connect(tid)
        self.addCleanup(holder.close)
        results: list = []

        def write(member):
            conn = tenancy.tenant_connect(tid)
            try:
                people.change_roles(conn, [people.assign("spouse", member)],
                                    seen={"spouse": "none"})
                results.append("saved")
            except people.PeopleError as e:
                results.append(str(e))
            finally:
                conn.close()
        with holder.transaction():
            people._lock(holder)
            threads = [threading.Thread(target=write, args=(m,))
                       for m in (self.alex, self.sam)]
            for t in threads:
                t.start()
            time.sleep(0.5)
        for t in threads:
            t.join(30)
        self.assertEqual(sorted(results),
                         ["The spouse changed meanwhile — reload", "saved"])
        self.assertEqual(len(_rows(self.conn, "spouse")), 1)


# ---- a restore decides each role whole ------------------------------------

def _fresh():
    _ensure_db()
    admin = tenancy.admin_connect()
    tid = tenancy.create_tenant(admin, f"roles-{uuid.uuid4().hex[:8]}")
    admin.close()
    conn = tenancy.tenant_connect(tid)
    write_config(conn)
    return conn


def _without_person(data: bytes, pid: str) -> bytes:
    """The archive with one person's household_members row left out."""
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            body = src.read(info.filename)
            if info.filename == "household_members.csv":
                body = b"\n".join(line for line in body.split(b"\n")
                                  if pid.encode() not in line)
            z.writestr(info.filename, body)
    return buf.getvalue()


def _named(conn, role):
    names = {str(r["id"]): r["name"] for r in conn.execute(
        "SELECT id, name FROM household_members")}
    return [(s, names.get(m)) for s, m in _rows(conn, role)]


class ARestore(unittest.TestCase):
    PRIMARY = [(None, "Alex"), (D(2025, 7, 1), "Sam")]
    SPOUSE = [(None, "Sam"), (D(2025, 3, 1), None), (D(2025, 7, 1), "Alex")]

    def setUp(self):
        src = _fresh()
        self.addCleanup(src.close)
        self.alex = people.add(src, "Alex")["id"]
        self.sam = people.add(src, "Sam")["id"]
        _put(src, "primary", (None, self.alex), (D(2025, 7, 1), self.sam))
        _put(src, "spouse", (None, self.sam), (D(2025, 3, 1), None),
             (D(2025, 7, 1), self.alex))
        self.data = export.build_zip(src)

    def dest(self):
        conn = _fresh()
        self.addCleanup(conn.close)
        return conn

    def test_a_restore_onto_an_empty_household_keeps_every_dated_role_move(self):
        dest = self.dest()
        _, out = restore.restore_outcomes(dest, self.data)
        self.assertEqual(_named(dest, "primary"), self.PRIMARY)
        self.assertEqual(_named(dest, "spouse"), self.SPOUSE)
        self.assertEqual(out.written.get("member_roles"), 5)
        self.assertEqual({k: v for k, v in out.refused.items()
                          if k[0] == "member_roles"}, {})

    def test_a_restore_onto_a_held_role_lands_none_of_its_rows(self):
        dest = self.dest()
        robin = people.add(dest, "Robin")["id"]
        people.change_roles(dest, [people.assign("primary", robin)])
        _, out = restore.restore_outcomes(dest, self.data)
        self.assertEqual(_named(dest, "primary"), [(None, "Robin")])
        self.assertEqual(_named(dest, "spouse"), self.SPOUSE)
        self.assertEqual(out.refused.get(("member_roles", "present")), 2)

    def test_a_restored_role_naming_someone_who_did_not_land_is_left_out_whole(self):
        dest = self.dest()
        _, out = restore.restore_outcomes(
            dest, _without_person(self.data, self.sam))
        # both roles name Sam somewhere: neither lands a single row
        self.assertEqual(_rows(dest, "primary"), [])
        self.assertEqual(_rows(dest, "spouse"), [])
        self.assertEqual(out.refused.get(("member_roles", "orphaned")), 5)

    def test_a_restored_role_that_would_make_one_person_both_is_left_out(self):
        dest = self.dest()
        # the destination's Alex is the primary earner on every day; the
        # archive's spouse timeline gives Alex the spouse role from 07/01
        alex = people.add(dest, "Alex")["id"]
        people.change_roles(dest, [people.assign("primary", alex)])
        _, out = restore.restore_outcomes(dest, self.data)
        self.assertEqual(_named(dest, "primary"), [(None, "Alex")])
        self.assertEqual(_rows(dest, "spouse"), [])
        self.assertEqual(out.refused.get(("member_roles", "present")), 2)
        self.assertEqual(out.refused.get(("member_roles", "malformed")), 3)

    def test_a_role_saved_before_a_restore_is_held_by_it(self):
        dest = self.dest()
        robin = people.add(dest, "Robin")["id"]
        c = _client(dest)
        r = c.post("/api/people/roles", json={
            "role": "spouse", "member": robin, "seen": "none"})
        self.assertEqual(r.status_code, 200, r.text)
        _, out = restore.restore_outcomes(dest, self.data)
        self.assertEqual(_named(dest, "spouse"), [(None, "Robin")])
        self.assertEqual(_named(dest, "primary"), self.PRIMARY)
        self.assertEqual(out.refused.get(("member_roles", "present")), 3)

    def test_a_restored_timeline_lands_in_normal_form(self):
        from oikonome.sync import landers
        dest = self.dest()
        people.add(dest, "Alex")
        ctx = landers.Ctx.__new__(landers.Ctx)
        archived = str(uuid.uuid4())
        here = str(dest.execute("SELECT id FROM household_members"
                                ).fetchone()["id"])
        ctx.people, ctx.people_map = {here}, {archived: here}
        rows = [{"role": "primary", "member_id": archived, "since": ""},
                {"role": "primary", "member_id": archived,
                 "since": "2025-04-01"},
                {"role": "primary", "member_id": "", "since": "2025-06-01"},
                {"role": "primary", "member_id": "", "since": "2025-06-01"}]

        class Z:
            def namelist(self):
                return ["member_roles.csv"]
        with mock.patch.object(landers.R, "_rows", return_value=rows):
            landers._start_member_roles(dest, Z(), ctx)
        got = [landers._member_role(r, ctx, None) for r in rows]
        self.assertEqual([g if isinstance(g, landers.Refuse) else
                          (g["since"], g["member_id"]) for g in got],
                         [(None, here), landers.Refuse("malformed"),
                          (D(2025, 6, 1), None),
                          landers.Refuse("malformed")])


if __name__ == "__main__":
    unittest.main()
