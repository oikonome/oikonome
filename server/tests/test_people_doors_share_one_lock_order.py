"""The people doors take their locks in the one order and give up within
the request bound behind a restore (specs/person-attribution.md, "Locks").

The order is storage, pairing, identity, the people lock, then rows, then
the settings row. A person's door takes the people lock through
people.lock_for_request, which waits at most reanchor.REQUEST_LOCK_WAIT_MS
and then answers 409 "busy": a restore holds the lock for its whole
transaction, minutes on a large archive, and a door queued behind it
unbounded would pin one of the instance's few pooled connections. A
charge's door takes the pairing lock before the people lock, as the
restore does, so the two can only ever wait on each other one way. No
door counts what a change would move while it holds the people lock.
"""

from __future__ import annotations

import os
import pathlib
import re
import threading
import time
import unittest
import uuid
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from oikonome.db import tenancy
from psycopg.types.json import Jsonb

from oikonome.engine import attribution, people

from . import lock_order_hook as hook
from .lock_order_util import (backend_pid, deadlocks, deadlocks_since,
                              waits_on_a_lock)
from .util import TODAY, _ensure_db, add_txn, make_db, seed_accounts

PW = "correct-horse-battery"
# a door that has not given up by now is waiting out the restore
DOOR_BOUND_S = 9.0
# the stand-in restore lets go after this, so a door that waits it out
# returns (and fails the test) instead of hanging the run; it outlasts
# every door below asked one after another
RESTORE_HOLDS_S = 60.0
SERVER = pathlib.Path(__file__).resolve().parents[1] / "oikonome"


def _two_merchants(conn, rule: bool = True):
    """Two merchants with a row each and, with `rule`, a person rule on
    the first: (display of the first, name of the second, first's merchant
    id). Without one, the lock is taken all the same: a rule saved, or a
    string joined, while the merge runs must find it held."""
    from oikonome.engine import merchant_identity
    for name in ("CORNER GYM", "NORTHWIND FITNESS"):
        add_txn(conn, TODAY, 7.0, name, primary="PERSONAL_CARE")
    merchant_identity.resolve(conn)
    mid = conn.execute(
        "SELECT merchant_id FROM transactions WHERE name = 'CORNER GYM' "
        "AND merchant_id IS NOT NULL LIMIT 1").fetchone()["merchant_id"]
    have = {p["name"]: p["id"] for p in people.list_people(conn)}
    sam = have.get("Sam") or people.add(conn, "Sam")["id"]
    if "Alex" not in have:
        people.add(conn, "Alex")
    if rule:
        conn.execute("INSERT INTO person_rules (kind, key, shares) VALUES "
                     "('merchant', %s, %s)", (str(mid), Jsonb(
                         [{"member": sam, "pct": 100}])))
    display = conn.execute("SELECT name FROM merchants WHERE id = %s",
                           (mid,)).fetchone()["name"]
    target = conn.execute(
        "SELECT m.name FROM merchants m JOIN transactions t ON "
        "t.merchant_id = m.id WHERE t.name = 'NORTHWIND FITNESS' LIMIT 1"
    ).fetchone()["name"]
    return display, target, mid


class _PeopleLockHeld:
    """Another connection of the household holding only the people lock,
    as a person's door or a restore does, for `hold` seconds."""

    def __init__(self, tid, hold):
        self.tid, self.hold = tid, hold
        self.holding = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            with conn.transaction():
                people._lock(conn)
                self.holding.set()
                time.sleep(self.hold)
        finally:
            conn.close()

    def __enter__(self):
        self.thread.start()
        assert self.holding.wait(10)
        return self

    def __exit__(self, *exc):
        self.thread.join(30)


class _Restore:
    """A connection standing in for a restore: in its one transaction the
    storage, pairing and identity locks, then the people lock (as the
    household_members lander takes it), held until released."""

    def __init__(self, tid: str, hold_for: float | None = None):
        self.tid, self.hold_for = tid, hold_for
        self.holding = threading.Event()
        self.release = threading.Event()
        self.started = threading.Event()
        self.error: BaseException | None = None
        self.pid = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        from oikonome.web.bulk_import import hold_restore_write_locks
        conn = tenancy.tenant_connect(self.tid)
        try:
            self.pid = backend_pid(conn)
            self.started.set()
            with conn.transaction():
                hold_restore_write_locks(conn)
                people._lock(conn)
                self.holding.set()
                self.release.wait(self.hold_for)
        except BaseException as e:                       # noqa: BLE001
            self.error = e
        finally:
            conn.close()

    def start(self):
        self.thread.start()
        assert self.started.wait(10)
        return self

    def __enter__(self):
        self.start()
        assert self.holding.wait(10), "the restore never took its locks"
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(30)


class _SignedUp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.c = TestClient(self.app)
        email = f"people-{uuid.uuid4().hex[:10]}@example.dev"
        r = self.c.post("/api/signup", data={"email": email, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = self.c.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(self.tid)
        try:
            seed_accounts(conn)
            self.row = add_txn(conn, TODAY, 12.0, "CORNER GYM")
            self.alex = people.add(conn, "Alex")["id"]
            self.sam = people.add(conn, "Sam")["id"]
        finally:
            conn.close()

    def held(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return (conn.execute("SELECT count(*) AS n FROM household_members"
                                 ).fetchone()["n"],
                    conn.execute("SELECT people_override FROM transactions "
                                 "WHERE id = %s", (self.row,)
                                 ).fetchone()["people_override"],
                    conn.execute("SELECT count(*) AS n FROM person_rules"
                                 ).fetchone()["n"],
                    conn.execute("SELECT count(*) AS n FROM member_roles"
                                 ).fetchone()["n"])
        finally:
            conn.close()


class BehindARestore(_SignedUp):
    def test_a_people_door_during_a_restore_answers_busy_within_the_bound(self):
        before = self.held()
        doors = (
            ("member add", lambda: self.c.post("/api/people",
                                               json={"name": "Robin"})),
            ("rule", lambda: self.c.post("/api/people/rules", json={
                "kind": "category", "key": "TRAVEL", "member": self.sam})),
            ("role", lambda: self.c.post("/api/people/roles", json={
                "role": "spouse", "member": self.sam, "seen": "none"})),
            ("account", lambda: self.c.post("/api/accounts/card/person",
                                            json={"member": self.alex})),
            ("amazon account", lambda: self.c.post(
                "/api/people/amazon-accounts",
                json={"account": "amz-one", "member": self.sam})),
            ("charge", lambda: self.c.post(
                f"/api/transactions/{self.row}/people",
                json={"member": self.alex})),
        )
        with _Restore(self.tid, hold_for=RESTORE_HOLDS_S):
            for label, door in doors:
                t0 = time.monotonic()
                r = door()
                took = time.monotonic() - t0
                self.assertEqual(r.status_code, 409, (label, r.text))
                self.assertEqual(r.json().get("error"), "busy", label)
                self.assertEqual(r.headers.get("retry-after"), "2", label)
                self.assertLess(took, DOOR_BOUND_S, (label, took))
        self.assertEqual(self.held(), before)
        # once the restore is done the same edit goes through
        r = self.c.post(f"/api/transactions/{self.row}/people",
                        json={"member": self.alex})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_charge_people_edit_during_a_restore_never_deadlocks(self):
        """The door holds the pairing lock (shared) and is about to ask
        for the people lock when a restore arrives wanting pairing first:
        the restore waits for the door, the door finishes, the restore
        goes on. Asked the other way round, the two would deadlock."""
        real = people.lock_for_request
        restore = _Restore(self.tid)
        gate = threading.Event()

        def door_then_restore(conn):
            # the door holds pairing here; start the restore and let it
            # queue on that lock before the door asks for the people lock
            restore.start()
            for _ in range(100):
                if restore.pid and waits_on_a_lock(restore.pid, "advisory"):
                    break
                time.sleep(0.05)
            gate.set()
            real(conn)
        before = deadlocks()
        with mock.patch.object(people, "lock_for_request",
                               side_effect=door_then_restore, autospec=True):
            r = self.c.post(f"/api/transactions/{self.row}/people",
                            json={"member": self.alex})
        self.assertTrue(gate.is_set())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(restore.holding.wait(10), restore.error)
        restore.release.set()
        restore.thread.join(30)
        self.assertIsNone(restore.error)
        self.assertEqual(deadlocks_since(before), 0)


class AMergeBehindThePeopleLock(_SignedUp):
    def _merchant_of(self, conn, name):
        return conn.execute("SELECT merchant_id FROM transactions WHERE "
                            "name = %s", (name,)).fetchone()["merchant_id"]

    def test_a_worker_merge_waits_out_a_held_people_lock_and_completes(self):
        from oikonome.engine import merchant_dedup
        conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(conn.close)
        display, target, _mid = _two_merchants(conn)
        with _PeopleLockHeld(self.tid, 8.0):
            t0 = time.monotonic()
            # as the nightly split repair calls it: no request bound
            with conn.transaction():
                merchant_dedup.rename(conn, display, target)
            took = time.monotonic() - t0
        self.assertGreater(took, 6.0)
        self.assertEqual(self._merchant_of(conn, "CORNER GYM"),
                         self._merchant_of(conn, "NORTHWIND FITNESS"))

    def test_a_request_merge_behind_a_held_people_lock_answers_busy(self):
        conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(conn.close)
        display, target, mid = _two_merchants(conn, rule=False)
        with _PeopleLockHeld(self.tid, 20.0):
            t0 = time.monotonic()
            r = self.c.post("/api/merchants/rename",
                            json={"display": display, "to": target})
            took = time.monotonic() - t0
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json().get("error"), "busy")
        self.assertLess(took, DOOR_BOUND_S)
        self.assertEqual(self._merchant_of(conn, "CORNER GYM"), mid)
        self.assertFalse(conn.execute(
            "SELECT 1 FROM merchant_renames").fetchone())


class TheOneOrder(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        from oikonome.web import api, security
        from oikonome.web.session_user import current_user
        security._limiter._hits.clear()
        app = FastAPI()
        app.include_router(api.router)
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        app.dependency_overrides[current_user] = lambda: {
            "tenant_id": tid, "role": "owner"}
        self.c = TestClient(app)
        self.t = add_txn(self.conn, TODAY, 30.0, "CORNER GYM",
                         primary="PERSONAL_CARE")

    def _ranks(self, call):
        """The household locks a call asks for, in order, per transaction
        of its own connection (a rank already held is not asked again)."""
        seen: list = []
        real = hook._observe

        def observe(cur, query, params):
            r = hook.rank_of(query, params)
            if r is not None:
                seen.append(r)
            return real(cur, query, params)
        with mock.patch.object(hook, "_observe", side_effect=observe):
            resp = call()
        return resp, seen

    def test_every_people_door_takes_its_locks_in_the_one_order(self):
        c = self.c
        alex = people.add(self.conn, "Alex")["id"]
        sam = people.add(self.conn, "Sam")["id"]
        card_token = "u:00000000:" + "2" * 32
        self.conn.execute("INSERT INTO card_users (account_id, token) "
                          "VALUES ('card', %s)", (card_token,))
        self.conn.execute("INSERT INTO amazon_orders (dedup_key, account, "
                          "date, amount, is_refund) VALUES ('o-1', 'amz-one', "
                          "%s, -12, 0)", (TODAY,))
        counted_under_lock: list = []
        real_shares = attribution.shares_for

        def shares_for(conn, *a, **kw):
            if conn.execute(
                    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND "
                    "classid = %s AND pid = pg_backend_pid()",
                    (people._LOCK,)).fetchone():
                counted_under_lock.append(1)
            return real_shares(conn, *a, **kw)
        robin = {}
        doors = [
            ("member add", False,
             lambda: robin.update(c.post("/api/people", json={
                 "name": "Robin"}).json()["person"]) or robin),
            ("member edit", False,
             lambda: c.post(f"/api/people/{alex}", json={"colour":
                                                          "#123456"})),
            ("member order", False,
             lambda: c.post("/api/people/order",
                            json={"ids": [sam, alex, robin["id"]]})),
            ("roles", False,
             lambda: c.post("/api/people/roles",
                            json={"primary": alex, "spouse": sam})),
            ("charge", True,
             lambda: c.post(f"/api/transactions/{self.t}/people",
                            json={"member": sam})),
            ("charge clear", True,
             lambda: c.delete(f"/api/transactions/{self.t}/people")),
            ("rule", False,
             lambda: c.post("/api/people/rules", json={
                 "kind": "category", "key": "PERSONAL_CARE",
                 "member": sam})),
            ("account", False,
             lambda: c.post("/api/accounts/card/person",
                            json={"member": alex})),
            ("card user", False,
             lambda: c.post("/api/people/card-users", json={
                 "account_id": "card", "token": card_token,
                 "member": sam})),
            ("amazon account", False,
             lambda: c.post("/api/people/amazon-accounts", json={
                 "account": "amz-one", "member": alex})),
            ("old account owner", False,
             lambda: c.post("/api/accounts/card/owner",
                            json={"owner": "Sam"})),
            ("old charge owner", True,
             lambda: c.post(f"/api/transactions/{self.t}/owner",
                            json={"owner": "Alex"})),
            ("member archive", False,
             lambda: c.post(f"/api/people/{robin['id']}/archive")),
            ("member unarchive", False,
             lambda: c.post(f"/api/people/{robin['id']}/unarchive")),
            ("member remove", False,
             lambda: c.delete(f"/api/people/{robin['id']}")),
        ]
        with mock.patch.object(attribution, "shares_for",
                               side_effect=shares_for):
            for label, pairs, door in doors:
                resp, ranks = self._ranks(door)
                status = getattr(resp, "status_code", 200)
                self.assertEqual(status, 200, (label, getattr(
                    resp, "text", "")))
                self.assertIn(3.5, ranks, label)
                self.assertEqual(ranks, sorted(ranks), (label, ranks))
                if pairs:
                    self.assertLess(ranks.index(2), ranks.index(3.5), label)
            rid = c.get("/api/people/rules").json()["rules"][0]["id"]
            for label, door in (
                    ("rule off", lambda: c.post(
                        f"/api/people/rules/{rid}/enabled",
                        json={"enabled": False})),
                    ("rule seen", lambda: c.post(
                        f"/api/people/rules/{rid}/seen")),
                    ("rule delete", lambda: c.delete(
                        f"/api/people/rules/{rid}"))):
                resp, ranks = self._ranks(door)
                self.assertEqual(resp.status_code, 200, (label, resp.text))
                self.assertIn(3.5, ranks, label)
                self.assertEqual(ranks, sorted(ranks), (label, ranks))
        self.assertEqual(counted_under_lock, [])

    def test_a_machine_moving_a_persons_id_holds_the_people_lock(self):
        """A stale split's lines kept on their charge, and a category
        rename carrying a rule and lines' people, move a person's id from
        one place to another: under the people lock, so a removal reading
        every place a person is named never sees it in neither."""
        from oikonome.engine import splits
        from oikonome.engine.compat import jsonb
        sam = people.add(self.conn, "Sam")["id"]
        people.add(self.conn, "Alex")
        splits.set_split(self.conn, self.t, [
            {"category": "PERSONAL_CARE", "amount": 20},
            {"category": "TRAVEL", "amount": 10}])
        self.conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                          "txn_id = %s AND line = 2",
                          (jsonb([{"member": sam, "pct": 100}]), self.t))
        self.conn.execute("UPDATE transactions SET amount = 35 WHERE id = %s",
                          (self.t,))
        n, ranks = self._ranks(lambda: splits.drop_stale(self.conn))
        self.assertEqual(n, 2)
        self.assertIn(3.5, ranks)
        self.c.post("/api/people/rules", json={
            "kind": "category", "key": "Invented Hobby", "member": sam})
        add_txn(self.conn, TODAY, 9.0, "CORNER SHOP", primary="Invented Hobby")
        r, ranks = self._ranks(lambda: self.c.post(
            "/api/categories/rename", json={"old": "Invented Hobby",
                                            "new": "Invented Craft"}))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(3.5, ranks)
        self.assertEqual(ranks, sorted(ranks))

    def test_a_merchant_merge_holds_the_people_lock_before_its_row_writes(self):
        """A rename onto another merchant's name is a merge, and a person
        rule on the merged merchant follows it. The people lock comes
        after identity and before the merge writes any ledger row, as a
        charge's people door takes it before writing its row, so the two
        never wait on each other both ways."""
        sam = people.add(self.conn, "Sam")["id"]
        people.add(self.conn, "Alex")
        for name in ("CORNER GYM", "NORTHWIND FITNESS"):
            add_txn(self.conn, TODAY, 7.0, name, primary="PERSONAL_CARE")
        from oikonome.engine import merchant_identity
        merchant_identity.resolve(self.conn)
        mid = self.conn.execute(
            "SELECT merchant_id FROM transactions WHERE name = 'CORNER GYM' "
            "AND merchant_id IS NOT NULL LIMIT 1").fetchone()["merchant_id"]
        self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": str(mid), "member": sam})
        display = self.conn.execute("SELECT name FROM merchants WHERE id = %s",
                                    (mid,)).fetchone()["name"]
        target = self.conn.execute(
            "SELECT m.name FROM merchants m JOIN transactions t ON "
            "t.merchant_id = m.id WHERE t.name = 'NORTHWIND FITNESS' LIMIT 1"
        ).fetchone()["name"]
        order: list = []
        real = hook._observe

        def observe(cur, query, params):
            low = str(query).lower()
            r = hook.rank_of(query, params)
            if r is not None:
                order.append(r)
            elif low.lstrip().startswith("update transactions"):
                order.append("row")
            return real(cur, query, params)
        with mock.patch.object(hook, "_observe", side_effect=observe):
            r = self.c.post("/api/merchants/rename",
                            json={"display": display, "to": target})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(3.5, order)
        self.assertIn("row", order)
        self.assertLess(order.index(3.5), order.index("row"), order)
        self.assertEqual(order.index(3), min(
            i for i, x in enumerate(order) if x != 2), order)

    def test_the_re_resolve_takes_identity_then_people_before_anything(self):
        from oikonome.engine import merchant_identity
        display, target, mid = _two_merchants(self.conn, rule=False)
        raw = self.conn.execute(
            "SELECT raw_merchant FROM merchant_canonical WHERE merchant_id "
            "= %s LIMIT 1", (mid,)).fetchone()["raw_merchant"]
        order: list = []
        real = hook._observe

        def observe(cur, query, params):
            r = hook.rank_of(query, params)
            low = str(query).lower().lstrip()
            if r is not None:
                order.append(r)
            elif low.startswith(("update ", "insert ", "delete ")):
                order.append("write")
            return real(cur, query, params)
        with mock.patch.object(hook, "_observe", side_effect=observe):
            merchant_identity.re_resolve_recleaned(self.conn, {raw: mid})
        self.assertEqual(order[:2], [3, 3.5], order)

    def test_keeping_a_stale_splits_lines_never_overwrites_a_concurrent_edit(self):
        """The stale sweep keeps a split's lines' people on the charge,
        reading the charge's own edit for a line that has none. A person's
        edit of the charge made meanwhile is what it reads, never the
        value from before it."""
        from oikonome.engine import splits
        from oikonome.engine.compat import jsonb
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        sam = people.add(self.conn, "Sam")["id"]
        alex = people.add(self.conn, "Alex")["id"]
        robin = people.add(self.conn, "Robin")["id"]
        self.conn.execute("UPDATE transactions SET people_override = %s "
                          "WHERE id = %s", (jsonb([{"member": alex,
                                                    "pct": 100}]), self.t))
        splits.set_split(self.conn, self.t, [
            {"category": "PERSONAL_CARE", "amount": 20},
            {"category": "TRAVEL", "amount": 10}])
        self.conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                          "txn_id = %s AND line = 1",
                          (jsonb([{"member": sam, "pct": 100}]), self.t))
        self.conn.execute("UPDATE transactions SET amount = 35 WHERE id = %s",
                          (self.t,))
        editor = tenancy.tenant_connect(tid)
        self.addCleanup(editor.close)
        held = threading.Event()

        def edit():
            with editor.transaction():
                people._lock(editor)
                editor.execute("UPDATE transactions SET people_override = %s"
                               " WHERE id = %s", (jsonb([{"member": robin,
                                                          "pct": 100}]),
                                                  self.t))
                held.set()
                time.sleep(1.5)
        th = threading.Thread(target=edit, daemon=True)
        th.start()
        self.assertTrue(held.wait(10))
        splits.drop_stale(self.conn)
        th.join(30)
        kept = self.conn.execute("SELECT people_override FROM transactions "
                                 "WHERE id = %s", (self.t,)
                                 ).fetchone()["people_override"]
        who = {p["member"] for p in kept}
        self.assertEqual(who, {sam, robin}, kept)

    def test_no_request_door_takes_the_unbounded_people_lock(self):
        """Only the restore, the old-label conversion and workers wait on
        the people lock as long as it takes; every door is bounded."""
        src = (SERVER / "engine" / "people.py").read_text()
        callers = {}
        for fn in re.split(r"\ndef ", src)[1:]:
            name = fn.split("(", 1)[0]
            if re.search(r"(?<![\w.])_lock\(conn\)", fn):
                callers[name] = True
        self.assertEqual(set(callers), {"_lock", "lock_for_request",
                                        "from_owner_labels",
                                        "overrides_as_edits"})
        # the ledger locks a file import takes are a worker's and the
        # restore's (bulk_import.hold_ledger_write_locks); an upload door
        # takes them through the bounded sibling
        for path in (SERVER / "web").rglob("*.py"):
            text = path.read_text()
            if path.name == "bulk_import.py":
                text = "\ndef ".join(
                    fn for fn in text.split("\ndef ")
                    if not fn.startswith("hold_ledger_write_locks("))
            self.assertNotRegex(text, r"people\._lock\b", str(path))
        for path in ("web/pages.py", "web/api_imports.py",
                     "sync/pdfimport.py", "sync/ofximport.py"):
            self.assertNotRegex((SERVER / path).read_text(),
                                r"hold_ledger_write_locks\(conn\)", path)


if __name__ == "__main__":
    unittest.main()
