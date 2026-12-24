"""A contractor's payee renamed or merged before an update, and put back after.

An older release noted less of a merge on the 1099 mark: not whose each bank
string was. What it wrote is undone the way it undid it, and one thing is
certain on top: a tax number never ends, unsaid, on a payee who did not have
it before the merge. It comes off, and the answer to the undo names the
contractor to check.

Every record here is made by the functions of that release, and undone twice:
by that release's own undo and by today's. Names and figures are invented.
"""
import contextlib
import datetime as dt
import itertools
import unittest
from unittest import mock

from psycopg.errors import UniqueViolation

from oikonome.engine import (activity, entities, merchant_dedup,
                             merchant_identity, selfemploy)
from oikonome.sync.base import Transaction, upsert_transactions

from . import released_merchant_notes as released
from .util import make_db, write_config

A, B, C, NEW = "Aspen Tiling", "Birch Roofing", "Cedar Masonry", "Quill Works"
TIN = {A: "1111", B: "2222", C: "3333"}
# nothing said, marked, marked with a number, exempt, exempt with a number
STARTS = (None, (True, False), (True, True), (False, False), (False, True))
HISTORIES = (
    [(A, B)], [(A, NEW)], [(A, B), (B, NEW)], [(A, B), (B, C)],
    [(A, C), (B, C)], [(A, NEW), (B, NEW)], [(A, B), (B, A)],
    [(A, NEW), (B, A)])
# best first
RANKS = ("right", "a mark without a number astray", "number missing, named",
         "number astray, named", "number missing", "number astray", "stuck")


class MergedBeforeTheUpdateTests(unittest.TestCase):
    conn = None

    def tearDown(self):
        self.conn.close()

    def _household(self, starts):
        if self.conn is not None:          # many households, one connection
            self.conn.close()
        self.conn = conn = make_db()
        write_config(conn)
        self.eid = entities.create_entity(
            conn, name="Fabrikam Renovations", structure="sole_prop",
            business_start_date="2025-01-01")["id"]
        upsert_transactions(conn, [Transaction(
            id=n[0], account_id="chk", date=str(dt.date.today()), amount=800.0,
            name=n.upper(), merchant_name=n, raw={}) for n in (A, B, C)])
        for n, said in starts.items():
            if said:
                selfemploy.mark_vendor(conn, self.eid, n, reportable=said[0],
                                       tin_last4=TIN[n] if said[1] else None)
        return conn

    def _rename(self, conn, how, a, b):
        with conn.transaction():
            self.assertTrue(how(conn, a, b)["raws"])
            activity.record(conn, "a@example.com", "merchant", "renamed",
                            target=b, label=a)

    def _marks(self, conn):
        """{payee: [(reportable, last four), ...]}"""
        out: dict = {}
        for r in conn.execute("SELECT * FROM vendor_1099 "
                              "ORDER BY tin_last4, id").fetchall():
            name = conn.execute(
                "SELECT name FROM merchants WHERE id = %s",
                (merchant_identity._survivor(conn, r["merchant_id"]),)
                ).fetchone()["name"]
            out.setdefault(name, []).append((r["reportable"], r["tin_last4"]))
        return out

    def _undo_all(self, conn, first):
        """Undo every change, the latest or the earliest first; one that is
        refused waits for the others. Returns (what was said, all undone)."""
        said = ""
        while True:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM merchant_renames ORDER BY id").fetchall()]
            if not ids:
                return said, True
            for i in ids if first == "earliest" else ids[::-1]:
                with contextlib.suppress(LookupError, UniqueViolation):
                    with conn.transaction():
                        said += merchant_dedup.undo(conn, i)["note"] or ""
                    break
            else:
                return said, False

    def _grade(self, was, now, said, done):
        if not done:
            return "stuck"
        had = {(n, t) for n, ms in was.items() for _r, t in ms if t}
        has = {(n, t) for n, ms in now.items() for _r, t in ms if t}
        if has - had:
            who = {n for n, t in had if t in {t for _n, t in has - had}}
            return "number astray" + (
                ", named" if all(n in said for n in who) else "")
        if had - has:
            return "number missing" + (
                ", named" if all(n in said for n, _t in had - has) else "")
        return ("right" if was == now else "a mark without a number astray")

    def _put_back(self, starts, history, first, old):
        conn = self._household(starts)
        was = self._marks(conn)
        for a, b in history:
            self._rename(conn, released.rename, a, b)
        with mock.patch.object(
                selfemploy, "unfollow_merchant_rename",
                released.unfollow_marks) if old else contextlib.nullcontext():
            said, done = self._undo_all(conn, first)
        return self._grade(was, self._marks(conn), "" if old else said, done)

    def test_undoing_it_is_never_worse_than_before_the_update(self):
        for history in HISTORIES:
            for a, b in itertools.product(STARTS, STARTS):
                if a is b is None:
                    continue
                for first in ("latest", "earliest")[:len(history)]:
                    with self.subTest(history=history, a=a, b=b, first=first):
                        before, now = (self._put_back(
                            {A: a, B: b}, history, first, old)
                            for old in (True, False))
                        self.assertLessEqual(
                            RANKS.index(now), RANKS.index(before),
                            f"{before} -> {now}")
                        self.assertNotIn(now, (
                            "number missing", "number astray", "stuck"))

    def _merged(self, *history, **starts):
        conn = self._household({A: starts.get("a"), B: starts.get("b"),
                                C: starts.get("c")})
        self.was = self._marks(conn)
        for a, b in history:
            self._rename(conn, released.rename, a, b)
        return conn

    def test_a_marked_contractor_merged_into_an_unmarked_payee(self):
        for said in STARTS[1:]:
            with self.subTest(said=said):
                conn = self._merged((A, B), a=said)
                self.assertEqual(self._undo_all(conn, "latest"), ("", True))
                self.assertEqual(self._marks(conn), self.was)

    def test_a_number_that_would_stay_behind_comes_off_and_is_named(self):
        conn = self._merged((A, B), (B, NEW), a=(True, True))
        said, _done = self._undo_all(conn, "latest")
        self.assertIn(A, said)
        self.assertNotIn(TIN[A], [t for ms in self._marks(conn).values()
                                  for _r, t in ms])

    def test_a_number_a_person_gives_afterwards_stays(self):
        conn = self._merged((A, B), (B, NEW), a=(True, True))
        self._undo_all(conn, "latest")
        self._rename(conn, merchant_dedup.rename, C, NEW)
        selfemploy.mark_vendor(conn, self.eid, B, tin_last4=TIN[A])
        self._undo_all(conn, "latest")
        self.assertEqual(self._marks(conn)[B], [(True, TIN[A])])

    def test_a_merge_made_after_the_update_is_undone_with_the_older_ones(self):
        """An old record takes the old undo whole: the newer merge on it is
        noted the old way, and a number it cannot place is named."""
        for start in itertools.product(STARTS[1:3], STARTS):
            for old, new in itertools.product(
                    ([(A, B)], [(C, A), (A, NEW)]),
                    ([(B, C)], [(B, A)], [(NEW, B)],
                     [(B, C), (C, NEW)])):
                for first in ("latest", "earliest"):
                    with self.subTest(start=start, old=old, new=new,
                                      first=first):
                        conn = self._merged(*old, a=start[0], b=start[1])
                        for a, b in new:
                            if merchant_dedup.raw_strings_for(conn, a):
                                self._rename(conn, merchant_dedup.rename,
                                             a, b)
                        said, done = self._undo_all(conn, first)
                        self.assertNotIn(
                            self._grade(self.was, self._marks(conn), said,
                                        done),
                            ("number missing", "number astray", "stuck"))


if __name__ == "__main__":
    unittest.main()
