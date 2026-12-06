"""Every path that may write or move a person's id takes the household's
people lock first, in the one order (specs/person-attribution.md, "Locks").

The order is storage, pairing, identity, the people lock, then rows, then
the settings row. A person's removal reads every place a person can be
named under the people lock; a writer that moved or copied a person's id
without it could leave the id naming no one, or overwrite an edit made
meanwhile with what it read before. One test per rule below, then one
harness that walks every writer with a test fixture and checks the order
it asks for its locks in.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
import unittest
import uuid
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from oikonome.db import tenancy
from oikonome.engine import attribution, people
from oikonome.engine.compat import jsonb

from . import lock_order_hook as hook
from .test_people_doors_share_one_lock_order import (DOOR_BOUND_S, PW,
                                                     _PeopleLockHeld,
                                                     _Restore, _two_merchants)
from .util import TODAY, _ensure_db, add_txn, make_db, seed_accounts

PEOPLE = 3.5


def _events(call, *, by_txn: bool = False):
    """What a call asks for, in order: each household lock's rank, and
    "write" for each statement that writes or locks a row. With `by_txn`,
    a list of such lists, one per transaction the call ran."""
    seen: list = []
    alive: list = []
    real = hook._observe

    def observe(cur, query, params):
        r = hook.rank_of(query, params)
        low = str(query).lower().lstrip()
        out = real(cur, query, params)
        txn = hook._txns.get(cur.connection)
        alive.append(txn)            # held, so no two share an id()
        txn = id(txn)
        if r is not None:
            seen.append((txn, r))
        elif low.startswith(("update ", "insert ", "delete ")) or (
                any(f in low for f in (" for update", " for no key update",
                                       " for share", " for key share"))
                and "pg_advisory" not in low):
            seen.append((txn, "write"))
        return out
    with mock.patch.object(hook, "_observe", side_effect=observe):
        out = call()
    if not by_txn:
        return out, [e for _, e in seen]
    groups: dict = {}
    for txn, e in seen:
        groups.setdefault(txn, []).append(e)
    return out, list(groups.values())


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
    return TestClient(app), tid


def _one(member):
    return jsonb([{"member": str(member), "pct": 100}])


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.c, self.tid = _client(self.conn)
        self.sam = people.add(self.conn, "Sam")["id"]
        self.alex = people.add(self.conn, "Alex")["id"]
        self.t = add_txn(self.conn, TODAY, 30.0, "CORNER GYM",
                         primary="PERSONAL_CARE")

    def split(self, txn=None):
        from oikonome.engine import splits
        splits.set_split(self.conn, txn or self.t, [
            {"category": "PERSONAL_CARE", "amount": 20},
            {"category": "TRAVEL", "amount": 10}])

    def other(self):
        conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(conn.close)
        return conn


class LineEditsSerializeWithTheSplit(_Household):
    """Rule: a line's people edit or clear holds the charge's row after
    the people lock, as every writer of a split's lines does."""

    def _behind_a_clear(self, door):
        """`door` runs while another connection holds the charge's row
        and has deleted its lines, then commits."""
        other = self.other()
        out = {}
        ready = threading.Event()

        def run():
            ready.wait(10)
            out["r"] = door()
        th = threading.Thread(target=run, daemon=True)
        with other.transaction():
            other.execute("SELECT 1 FROM transactions WHERE id = %s "
                          "FOR UPDATE", (self.t,))
            other.execute("DELETE FROM transaction_splits WHERE txn_id = %s",
                          (self.t,))
            th.start()
            ready.set()
            time.sleep(1.5)
        th.join(30)
        return out["r"]

    def test_a_line_edit_racing_a_split_removal_never_answers_ok_for_nothing(self):
        self.split()
        r = self._behind_a_clear(lambda: self.c.post(
            f"/api/transactions/{self.t}/people",
            json={"line": 2, "member": self.sam}))
        self.assertEqual(r.status_code, 404, r.text)

    def test_a_line_clear_racing_a_split_removal_never_answers_ok_for_nothing(self):
        self.split()
        self.conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                          "txn_id = %s AND line = 2", (_one(self.sam), self.t))
        r = self._behind_a_clear(lambda: self.c.delete(
            f"/api/transactions/{self.t}/people?line=2"))
        self.assertEqual(r.status_code, 404, r.text)

    def test_a_line_clear_on_a_store_receipts_line_is_refused_with_words(self):
        self.split()
        self.conn.execute("UPDATE transaction_splits SET source = 'store', "
                          "people = %s WHERE txn_id = %s",
                          (_one(self.sam), self.t))
        r = self.c.delete(f"/api/transactions/{self.t}/people?line=1")
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("store receipt", r.text)

    def test_a_line_edit_or_clear_holds_the_charges_row_after_the_people_lock(self):
        self.split()
        for label, door in (
                ("edit", lambda: self.c.post(
                    f"/api/transactions/{self.t}/people",
                    json={"line": 1, "member": self.alex})),
                ("clear", lambda: self.c.delete(
                    f"/api/transactions/{self.t}/people?line=1"))):
            seen: list = []
            real = hook._observe

            def observe(cur, query, params):
                low = " ".join(str(query).lower().split())
                if hook.rank_of(query, params) == PEOPLE:
                    seen.append("people")
                elif low.startswith("select 1 from transactions") and \
                        "for update" in low:
                    seen.append("row")
                return real(cur, query, params)
            with mock.patch.object(hook, "_observe", side_effect=observe):
                r = door()
            self.assertEqual(r.status_code, 200, (label, r.text))
            self.assertEqual(seen[:2], ["people", "row"], (label, seen))


class ADoorHoldsTheBoundedLockBeforeAHelperTakesIt(unittest.TestCase):
    """Rule: a request door takes the people lock bounded before it calls
    an engine helper that takes it unbounded — a re-split behind a held
    people lock answers busy rather than writing past it or pinning a
    pooled connection."""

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
        r = self.c.post("/api/signup", data={
            "email": f"people-{uuid.uuid4().hex[:10]}@example.dev",
            "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = self.c.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(conn.close)
        self.conn = conn
        seed_accounts(conn)
        self.row = add_txn(conn, TODAY, 30.0, "CORNER GYM",
                           primary="PERSONAL_CARE")
        people.add(conn, "Alex")
        people.add(conn, "Sam")

    def test_a_resplit_behind_a_held_people_lock_answers_busy(self):
        with _PeopleLockHeld(self.tid, 20.0):
            t0 = time.monotonic()
            r = self.c.put(f"/api/transactions/{self.row}/split", json={
                "parts": [{"category": "PERSONAL_CARE", "amount": 20},
                          {"category": "TRAVEL", "amount": 10}]})
            took = time.monotonic() - t0
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json().get("error"), "busy")
        self.assertLess(took, DOOR_BOUND_S)
        self.assertFalse(self.conn.execute(
            "SELECT 1 FROM transaction_splits").fetchone())

    def test_a_merchant_door_behind_a_restore_answers_busy_within_the_bound(self):
        """The rename, merge and undo doors take the identity lock first;
        behind a restore, which holds it for minutes, they give up within
        the bound like every other door."""
        display, target, _mid = _two_merchants(self.conn, rule=False)
        doors = (
            ("rename", lambda: self.c.post(
                "/api/merchants/rename",
                json={"display": display, "to": target})),
            ("merge", lambda: self.c.post(
                "/api/merchants/merge",
                json={"pid": "1", "action": "reject"})),
            ("undo", lambda: self.c.post("/api/merchants/undo",
                                         json={"id": 1})))
        with _Restore(self.tid, hold_for=20.0):
            for label, door in doors:
                t0 = time.monotonic()
                r = door()
                took = time.monotonic() - t0
                self.assertEqual(r.status_code, 409, (label, r.text))
                self.assertEqual(r.json().get("error"), "busy", label)
                self.assertLess(took, DOOR_BOUND_S, (label, took))

    def test_an_upload_behind_a_held_people_lock_answers_busy(self):
        """A file import re-ids rows and retires twins, carrying their
        people: it takes the people lock with the ledger locks before its
        first row, bounded at a person's upload."""
        import psycopg
        from oikonome.sync import ofximport
        from .test_account_sources_keep_each_source_on_its_own_account \
            import OFX_TWO_CARDS
        from .util import write_config
        write_config(self.conn)
        with _PeopleLockHeld(self.tid, 20.0):
            t0 = time.monotonic()
            with self.assertRaises(psycopg.errors.LockNotAvailable):
                with self.conn.transaction():
                    ofximport.import_ofx(self.conn, "chk",
                                         OFX_TWO_CARDS)
            took = time.monotonic() - t0
        self.assertLess(took, DOOR_BOUND_S)

    def test_a_folder_import_of_a_statement_behind_a_held_lock_waits_and_lands(self):
        """The folder-import worker reads a PDF or OFX file and only then
        takes the ledger locks; its wait follows the worker, not the
        upload door: behind a held people lock it waits and lands."""
        from oikonome.jobs import bulk_import_job
        from .test_account_sources_keep_each_source_on_its_own_account \
            import OFX_TWO_CARDS
        from .util import write_config
        write_config(self.conn)
        before = self.conn.execute("SELECT count(*) AS n FROM transactions"
                                   ).fetchone()["n"]
        with _PeopleLockHeld(self.tid, 8.0):
            t0 = time.monotonic()
            out = bulk_import_job._run_one(
                self.conn, self.tid, {"account_id": "chk",
                                      "amount_sign": "bank"},
                "statement.ofx", OFX_TWO_CARDS)
            took = time.monotonic() - t0
        self.assertGreater(took, 6.0)
        self.assertNotIn("busy", str(out))
        self.assertGreater(self.conn.execute(
            "SELECT count(*) AS n FROM transactions").fetchone()["n"], before,
            out)


class APersonFilterIsBounded(_Household):
    def test_a_person_filter_reads_one_month_and_nothing_below_two(self):
        frag, args = attribution.filter_sql(
            self.conn, self.sam, dt.date(2026, 7, 1), dt.date(2026, 8, 1))
        self.assertEqual(frag, "t.id = ANY(%s)")
        with self.assertRaises(ValueError):
            attribution.filter_sql(self.conn, self.sam, dt.date(2026, 1, 1),
                                   dt.date(2026, 8, 1))
        people.archive(self.conn, self.alex)
        self.assertEqual(attribution.filter_sql(
            self.conn, self.sam, dt.date(2026, 7, 1), dt.date(2026, 8, 1)),
            ("FALSE", ()))

    def test_a_person_filter_beside_a_search_bucket_or_spend_view_is_refused(self):
        for q in ("q=gym", "cat=PERSONAL_CARE", "bucket=Food&y=2026&m=7",
                  "spend=x&y=2026&m=7", "date_from=2026-07-01"):
            r = self.c.get(f"/api/transactions?{q}&person={self.sam}")
            self.assertEqual(r.status_code, 400, (q, r.text))
            self.assertIn("one month's list", r.text, q)
        r = self.c.get(f"/api/transactions?y=2026&m=7&person={self.sam}")
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_person_filtered_download_holds_only_that_persons_rows(self):
        """The download is the list as a file: a person filter is the
        list's, with the list's refusals."""
        self.conn.execute("UPDATE transactions SET people_override = %s "
                          "WHERE id = %s", (_one(self.sam), self.t))
        add_txn(self.conn, TODAY, 17.0, "NORTHWIND FITNESS",
                primary="PERSONAL_CARE")
        r = self.c.get(f"/api/transactions/export?y=2026&m=7"
                       f"&person={self.sam}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("CORNER GYM", r.text)
        self.assertNotIn("NORTHWIND FITNESS", r.text)
        r = self.c.get(f"/api/transactions/export?q=gym&person={self.sam}")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("one month's list", r.text)


class SyncStepsTakeThePeopleLockNext(_Household):
    """Rule: a sync step holding the exclusive pairing lock takes the
    people lock next, before any row and before the settings row, so a
    person's removal never runs while a charge's people are mid-move."""

    def test_a_twin_carry_waits_for_a_persons_removal(self):
        from oikonome.sync import reanchor
        twin = add_txn(self.conn, TODAY, 30.0, "CORNER GYM",
                       primary="PERSONAL_CARE")
        self.conn.execute("UPDATE transactions SET removed = 1, "
                          "people_override = %s WHERE id = %s",
                          (_one(self.sam), self.t))
        with _PeopleLockHeld(self.tid, 2.0):
            t0 = time.monotonic()
            reanchor.carry(self.conn, self.t, twin)
            took = time.monotonic() - t0
        self.assertGreater(took, 1.0)
        self.assertEqual(self.conn.execute(
            "SELECT people_override FROM transactions WHERE id = %s",
            (twin,)).fetchone()["people_override"],
            [{"member": self.sam, "pct": 100}])


class DeletesAreExempt(_Household):
    """Rule: a path that only deletes whole rows takes no people lock (a
    delete only removes references); one that keeps the lines' people on
    the charge as it drops them is a writer and takes it."""

    def test_clearing_a_split_takes_no_people_lock_but_dropping_a_stale_one_does(self):
        from oikonome.engine import splits
        self.split()
        _, ev = _events(lambda: splits.clear_split(self.conn, self.t))
        self.assertNotIn(PEOPLE, ev)
        self.split()
        self.conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                          "txn_id = %s AND line = 2", (_one(self.sam), self.t))
        self.conn.execute("UPDATE transactions SET amount = 35 WHERE id = %s",
                          (self.t,))
        n, ev = _events(lambda: splits.drop_stale(self.conn))
        self.assertEqual(n, 2)
        self.assertLess(ev.index(PEOPLE), ev.index("write"), ev)


class EveryPlaceAPersonIsNamedIsKnown(_Household):
    """Rule: every column that can hold a person's id is in the list a
    removal reads, and the old-label conversions that write them take the
    lock before they read the labels."""

    def test_every_person_bearing_column_is_read_by_a_removal(self):
        from oikonome.engine.people import _HISTORY
        held = " ".join(q for _, q in _HISTORY)
        fk = self.conn.execute(
            """SELECT c.conrelid::regclass::text AS t, a.attname AS col
                 FROM pg_constraint c
                 JOIN pg_attribute a ON a.attrelid = c.conrelid
                                    AND a.attnum = ANY(c.conkey)
                WHERE c.contype = 'f' AND a.attname <> 'tenant_id'
                  AND c.confrelid = 'household_members'::regclass""").fetchall()
        self.assertTrue(fk)
        for r in fk:
            self.assertIn(f"FROM {r['t']} WHERE {r['col']}", held, r)
        for table, col in (("transactions", "people_override"),
                           ("transaction_splits", "people"),
                           ("person_rules", "shares")):
            self.assertIn(f"FROM {table} WHERE {col}", held)

    def test_converting_old_labels_takes_the_people_lock_before_reading_them(self):
        for fn in (people.from_owner_labels, people.overrides_as_edits):
            self.conn.execute("UPDATE transactions SET owner_override = "
                              "'Sam' WHERE id = %s", (self.t,))
            reads: list = []
            real = hook._observe

            def observe(cur, query, params):
                r = hook.rank_of(query, params)
                if r is not None:
                    reads.append(r)
                elif "owner_override" in str(query):
                    reads.append("labels")
                return real(cur, query, params)
            with self.conn.transaction(), mock.patch.object(
                    hook, "_observe", side_effect=observe):
                fn(self.conn)
            self.assertIn(PEOPLE, reads, fn.__name__)
            self.assertLess(reads.index(PEOPLE), reads.index("labels"),
                            (fn.__name__, reads))


class TheOldOwnerDoorsJudgeUnderTheLock(_Household):
    """An old client's owner label decides a person only by what holds
    under the people lock: a second person added meanwhile is seen."""

    def test_an_old_owner_label_sent_while_a_second_person_is_added_names_them(self):
        conn = make_db()
        self.addCleanup(conn.close)
        c, tid = _client(conn)
        people.add(conn, "Alex")
        adder = tenancy.tenant_connect(tid)
        self.addCleanup(adder.close)
        out = {}
        go = threading.Event()

        def door():
            go.wait(10)
            out["r"] = c.post("/api/accounts/card/owner",
                              json={"owner": "Robin"})
        th = threading.Thread(target=door, daemon=True)
        with adder.transaction():
            people._lock(adder)
            people.add(adder, "Robin")
            th.start()
            go.set()
            time.sleep(1.5)
        th.join(30)
        self.assertEqual(out["r"].status_code, 200, out["r"].text)
        robin = conn.execute("SELECT id FROM household_members WHERE name = "
                             "'Robin'").fetchone()["id"]
        self.assertEqual(conn.execute(
            "SELECT default_member_id FROM accounts WHERE id = 'card'"
        ).fetchone()["default_member_id"], robin)


class RuleDoorsCheckTheirMerchantUnderTheLock(_Household):
    """Rule: a door that keys a rule on a merchant checks the merchant
    again under the people lock — one merged away meanwhile is refused,
    never saved on a merchant nothing shows."""

    def test_a_rule_on_a_merchant_merged_away_meanwhile_is_refused_with_words(self):
        _display, _target, mid = _two_merchants(self.conn, rule=False)
        into = self.conn.execute(
            "SELECT id FROM merchants WHERE id <> %s AND merged_into IS NULL "
            "LIMIT 1", (mid,)).fetchone()["id"]
        other = self.other()
        real = people.lock_for_request

        def merged_first(conn):
            other.execute("UPDATE merchants SET merged_into = %s WHERE "
                          "id = %s", (into, mid))
            real(conn)
        with mock.patch.object(people, "lock_for_request",
                               side_effect=merged_first, autospec=True):
            r = self.c.post("/api/people/rules", json={
                "kind": "merchant", "key": str(mid), "member": self.sam})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("merged", r.text)
        self.assertFalse(self.conn.execute(
            "SELECT 1 FROM person_rules WHERE key = %s", (str(mid),)
        ).fetchone())

    def _rule_id(self, kind, key):
        return self.conn.execute(
            "SELECT id FROM person_rules WHERE kind = %s AND key = %s",
            (kind, str(key))).fetchone()["id"]

    def test_switching_on_a_rule_of_a_merchant_merged_away_is_refused_naming_where(self):
        from oikonome.engine import merchant_dedup
        display, target, mid = _two_merchants(self.conn)
        nf = self.conn.execute("SELECT merchant_id FROM transactions WHERE "
                               "name = 'NORTHWIND FITNESS'"
                               ).fetchone()["merchant_id"]
        self.conn.execute("INSERT INTO person_rules (kind, key, shares) "
                          "VALUES ('merchant', %s, %s)", (str(nf), Jsonb(
                              [{"member": self.alex, "pct": 100}])))
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)
        rid = self._rule_id("merchant", mid)
        r = self.c.post(f"/api/people/rules/{rid}/enabled",
                        json={"enabled": True})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn(f"was merged into {target} — change {target}'s "
                      "person instead", r.text)
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": str(mid), "member": self.sam})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn(f"merged into {target}", r.text)
        self.assertFalse(self.conn.execute(
            "SELECT enabled FROM person_rules WHERE id = %s", (rid,)
        ).fetchone()["enabled"])

    def test_switching_on_a_rule_of_a_category_merged_away_is_refused_naming_where(self):
        add_txn(self.conn, TODAY, 9.0, "CORNER SHOP", primary="Invented Hobby")
        add_txn(self.conn, TODAY, 4.0, "CORNER KIOSK",
                primary="Invented Craft")
        for key, member in (("Invented Hobby", self.sam),
                            ("Invented Craft", self.alex)):
            r = self.c.post("/api/people/rules", json={
                "kind": "category", "key": key, "member": member})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.c.post("/api/categories/rename", json={
            "old": "Invented Hobby", "new": "Invented Craft"})
        self.assertEqual(r.status_code, 200, r.text)
        rid = self._rule_id("category", "Invented Hobby")
        r = self.c.post(f"/api/people/rules/{rid}/enabled",
                        json={"enabled": True})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("Invented Hobby was merged into Invented Craft — "
                      "change Invented Craft's person instead", r.text)
        r = self.c.post("/api/people/rules", json={
            "kind": "category", "key": "Invented Hobby", "member": self.alex})
        self.assertEqual(r.status_code, 409, r.text)
        # switching it off, or marking it seen, is still allowed
        r = self.c.post(f"/api/people/rules/{rid}/seen")
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_restored_rule_of_an_unknown_kind_is_refused_alone(self):
        from oikonome.sync import landers
        out = landers._person_rule(
            {"kind": "card_user", "key": "token", "id": "x",
             "shares": [{"member": None, "pct": 100}]},
            None, {})
        self.assertIsInstance(out, landers.Refuse)


class APausedRuleCountsAsNoRuleInAMerge(_Household):
    """When a merge, a fold, a split or a category rename moves rules, a
    paused rule counts as no rule: the rule in force wins; nothing in
    force is deleted or lost; every rule turned off says whose its charges
    read now, and the Doctor names it when a charge changed person."""

    def _who(self, name):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE name = %s", (name,))]
        return {tuple(sorted(str(m) for m, _f in a.parts))
                for a in attribution.shares_for(self.conn, ids).values()}

    def _rule(self, kind, key, member, *, paused=False):
        r = self.c.post("/api/people/rules", json={
            "kind": kind, "key": str(key), "member": member})
        self.assertEqual(r.status_code, 200, r.text)
        if paused:
            rid = r.json()["rule"]["id"]
            r = self.c.post(f"/api/people/rules/{rid}/enabled",
                            json={"enabled": False})
            self.assertEqual(r.status_code, 200, r.text)

    def _rules(self):
        return {r["key"]: r for r in self.conn.execute(
            "SELECT key, shares, enabled, disabled_reason, reason_seen "
            "FROM person_rules")}

    def _doctor_names_it(self):
        from oikonome.web import doctor
        return any(x["name"] == "people rules turned off by a merge"
                   and not x["ok"] for x in doctor.checks(self.tid))

    def _merchants(self, loser, survivor):
        """(display, target, loser id, survivor id) with the rules given as
        (member, paused) or None."""
        from oikonome.engine import merchant_dedup
        display, target, mid = _two_merchants(self.conn, rule=False)
        nf = self.conn.execute("SELECT merchant_id FROM transactions WHERE "
                               "name = 'NORTHWIND FITNESS'"
                               ).fetchone()["merchant_id"]
        for key, spec in ((mid, loser), (nf, survivor)):
            if spec:
                self._rule("merchant", key, spec[0], paused=spec[1])
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)
        return str(mid), str(nf)

    def test_a_merchant_in_force_merged_into_one_whose_rule_is_paused_keeps_its_person(self):
        old, new = self._merchants((self.alex, False), (self.alex, True))
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        rules = self._rules()
        self.assertTrue(rules[new]["enabled"])
        self.assertFalse(rules[old]["enabled"])
        self.assertIn("paused rule, set aside", rules[old]["disabled_reason"])

    def test_a_merchant_in_force_with_another_share_takes_over_a_paused_rule(self):
        old, new = self._merchants((self.alex, False), (self.sam, True))
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})
        self.assertTrue(self._rules()[new]["enabled"])
        self.assertTrue(self._doctor_names_it())

    def test_a_merchant_merged_into_one_with_its_own_rule_says_truly_where_charges_went(self):
        old, new = self._merchants((self.alex, False), (self.sam, False))
        self.assertEqual(self._who("CORNER GYM"), {(self.sam,)})
        note = self._rules()[old]["disabled_reason"]
        self.assertIn("2 charges moved from Alex to Sam", note)
        self.assertTrue(self._doctor_names_it())

    def test_two_paused_merchant_rules_stay_paused_and_the_doctor_is_quiet(self):
        old, new = self._merchants((self.alex, True), (self.sam, True))
        rules = self._rules()
        self.assertFalse(rules[new]["enabled"])
        self.assertIsNone(rules[new]["disabled_reason"])
        self.assertIn("whose rule is paused too — 0 charges moved",
                      rules[old]["disabled_reason"])
        self.assertTrue(rules[old]["reason_seen"])
        self.assertFalse(self._doctor_names_it())

    def test_a_paused_merchant_rule_merged_into_one_in_force_says_so(self):
        old, new = self._merchants((self.alex, True), (self.sam, False))
        self.assertEqual(self._who("CORNER GYM"), {(self.sam,)})
        self.assertIn("moved from the other rules to Sam",
                      self._rules()[old]["disabled_reason"])

    def _on_accounts(self, a_default, b_default):
        """CORNER GYM's charges on the card, NORTHWIND FITNESS's on
        checking, each account given a person."""
        self.conn.execute("UPDATE transactions SET account_id = 'chk' WHERE "
                          "name = 'NORTHWIND FITNESS'")
        for acct, member in (("card", a_default), ("chk", b_default)):
            r = self.c.post(f"/api/accounts/{acct}/person",
                            json={"member": member})
            self.assertEqual(r.status_code, 200, r.text)

    def _merge_with_defaults(self, a_default, b_default, a_rule, b_rule):
        from oikonome.engine import merchant_dedup
        display, target, mid = _two_merchants(self.conn, rule=False)
        self._on_accounts(a_default, b_default)
        nf = self.conn.execute("SELECT merchant_id FROM transactions WHERE "
                               "name = 'NORTHWIND FITNESS'"
                               ).fetchone()["merchant_id"]
        self._rule("merchant", mid, a_rule)
        self._rule("merchant", nf, b_rule, paused=True)
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)

    def test_the_doctor_counts_the_survivors_own_charges_that_change_person(self):
        self._merge_with_defaults(self.alex, self.sam, self.alex, self.sam)
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})
        self.assertTrue(self._doctor_names_it())

    def test_the_doctor_is_quiet_when_no_charge_changed_person(self):
        self._merge_with_defaults(self.sam, self.alex, self.alex, self.sam)
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        self.assertFalse(self._doctor_names_it())

    def test_a_set_aside_category_used_again_meanwhile_can_be_switched_on(self):
        """Whether the category is carried is read under the people lock:
        a charge put in it after the door's first read lets the rule on."""
        self._categories((self.sam, False), (self.alex, False))
        rid = self.conn.execute(
            "SELECT id FROM person_rules WHERE key = 'Invented Hobby'"
        ).fetchone()["id"]
        other = self.other()
        real = people.lock_for_request

        def used_again(conn):
            add_txn(other, TODAY, 3.0, "CORNER STALL",
                    primary="Invented Hobby")
            real(conn)
        with mock.patch.object(people, "lock_for_request",
                               side_effect=used_again, autospec=True):
            r = self.c.post(f"/api/people/rules/{rid}/enabled",
                            json={"enabled": True})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_category_renamed_back_leaves_its_own_rule_paused_not_merged(self):
        self._categories((self.sam, False), (self.alex, False))
        craft = self.conn.execute(
            "SELECT id FROM person_rules WHERE key = 'Invented Craft'"
        ).fetchone()["id"]
        self.assertEqual(self.c.delete(f"/api/people/rules/{craft}")
                         .status_code, 200)
        r = self.c.post("/api/categories/rename", json={
            "old": "Invented Craft", "new": "Invented Hobby"})
        self.assertEqual(r.status_code, 200, r.text)
        rule = self._rules()["Invented Hobby"]
        self.assertNotIn("merged into Invented Hobby",
                         rule["disabled_reason"])
        rid = self.conn.execute(
            "SELECT id FROM person_rules WHERE key = 'Invented Hobby'"
        ).fetchone()["id"]
        r = self.c.post(f"/api/people/rules/{rid}/enabled",
                        json={"enabled": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._who("CORNER SHOP"), {(self.sam,)})

    def test_a_paused_rule_a_split_noted_still_moves_in_a_later_merge(self):
        _display, _target, mid = _two_merchants(self.conn, rule=False)
        nf = self.conn.execute("SELECT merchant_id FROM transactions WHERE "
                               "name = 'NORTHWIND FITNESS'"
                               ).fetchone()["merchant_id"]
        third = self.conn.execute(
            "INSERT INTO merchants (name) VALUES ('Invented Annex') "
            "RETURNING id").fetchone()["id"]
        self._rule("merchant", mid, self.alex)
        self._rule("merchant", nf, self.sam, paused=True)
        with self.conn.transaction():
            attribution.follow_merchant_split(self.conn, mid, [nf],
                                              keep_old=True)
            attribution.follow_merchant(self.conn, [nf], third,
                                        "Invented Annex")
        rules = self._rules()
        self.assertIn(str(third), rules)
        self.assertNotIn(str(nf), rules)

    def test_a_split_never_lands_on_a_paused_rule_silently(self):
        """A split copies a rule in force to each part with none; a part
        whose own rule is paused keeps it, and says the split brought a
        rule it did not take, for the Doctor to name."""
        _display, _target, mid = _two_merchants(self.conn, rule=False)
        nf = self.conn.execute("SELECT merchant_id FROM transactions WHERE "
                               "name = 'NORTHWIND FITNESS'"
                               ).fetchone()["merchant_id"]
        fresh = self.conn.execute(
            "INSERT INTO merchants (name) VALUES ('Invented Annex') "
            "RETURNING id").fetchone()["id"]
        self._rule("merchant", mid, self.alex)
        self._rule("merchant", nf, self.sam, paused=True)
        with self.conn.transaction():
            attribution.follow_merchant_split(self.conn, mid, [nf, fresh],
                                              keep_old=True)
        rules = self._rules()
        self.assertTrue(rules[str(fresh)]["enabled"])
        self.assertFalse(rules[str(nf)]["enabled"])
        self.assertIn("did not bring Alex's rule",
                      rules[str(nf)]["disabled_reason"])
        self.assertTrue(self._doctor_names_it())

    def _categories(self, loser, survivor, a="Invented Hobby",
                    b="Invented Craft"):
        add_txn(self.conn, TODAY, 9.0, "CORNER SHOP", primary=a)
        add_txn(self.conn, TODAY, 4.0, "CORNER KIOSK", primary=b)
        for key, spec in ((a, loser), (b, survivor)):
            if spec:
                self._rule("category", key, spec[0], paused=spec[1])
        r = self.c.post("/api/categories/rename", json={"old": a, "new": b})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_category_in_force_merged_into_one_whose_rule_is_paused_keeps_its_person(self):
        self._categories((self.alex, False), (self.alex, True))
        self.assertEqual(self._who("CORNER SHOP"), {(self.alex,)})
        rules = self._rules()
        self.assertTrue(rules["Invented Craft"]["enabled"])
        self.assertIn("paused rule, set aside",
                      rules["Invented Hobby"]["disabled_reason"])

    def test_two_paused_category_rules_stay_paused(self):
        self._categories((self.alex, True), (self.sam, True))
        rules = self._rules()
        self.assertFalse(rules["Invented Craft"]["enabled"])
        self.assertIn("whose rule is paused too",
                      rules["Invented Hobby"]["disabled_reason"])

    def test_renaming_a_category_back_onto_a_name_holding_a_set_aside_rule_keeps_its_person(self):
        self._categories((self.sam, False), (self.alex, False))
        # Invented Hobby's rule is now set aside; Craft goes back to Hobby
        r = self.c.post("/api/categories/rename", json={
            "old": "Invented Craft", "new": "Invented Hobby"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._who("CORNER KIOSK"), {(self.alex,)})
        self.assertEqual(self._who("CORNER SHOP"), {(self.alex,)})

    def test_a_category_merged_on_twice_is_named_where_it_lives_today(self):
        add_txn(self.conn, TODAY, 5.0, "CORNER STUDIO",
                primary="Invented Pottery")
        self._categories((self.sam, False), (self.alex, False))
        self._rule("category", "Invented Pottery", self.sam)
        r = self.c.post("/api/categories/rename", json={
            "old": "Invented Craft", "new": "Invented Pottery"})
        self.assertEqual(r.status_code, 200, r.text)
        rid = self.conn.execute(
            "SELECT id FROM person_rules WHERE key = 'Invented Hobby'"
        ).fetchone()["id"]
        r = self.c.post(f"/api/people/rules/{rid}/enabled",
                        json={"enabled": True})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("Invented Hobby was merged into Invented Pottery",
                      r.text)


class MerchantMovesCarryTheirRules(_Household):
    """Rule: every move of a bank string from one merchant to another
    carries the merchant's person rule with it (one mover,
    reconcile_raws, under the people lock)."""

    def _sam_decides(self, name):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE name = %s", (name,))]
        got = attribution.shares_for(self.conn, ids)
        return all(any(str(m) == self.sam for m, _f in a.parts)
                   for a in got.values()) and bool(got)

    def _who(self, name):
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM transactions WHERE name = %s", (name,))]
        return {tuple(sorted(str(m) for m, _f in a.parts))
                for a in attribution.shares_for(self.conn, ids).values()}

    def _survivor_rule(self, member):
        """Set the rule on NORTHWIND FITNESS's merchant to `member`, as the
        rules door would after the merge."""
        mid = self.conn.execute(
            "SELECT merchant_id FROM transactions WHERE name = "
            "'NORTHWIND FITNESS'").fetchone()["merchant_id"]
        r = self.c.post("/api/people/rules", json={
            "kind": "merchant", "key": str(mid), "member": member})
        self.assertEqual(r.status_code, 200, r.text)

    def _merge_then_undo(self, rules, between=None):
        """CORNER GYM merged into NORTHWIND FITNESS and the merge undone,
        with `rules` ({name: member}) on the two merchants first and
        `between` run after the merge."""
        from oikonome.engine import merchant_dedup
        display, target, _mid = _two_merchants(self.conn, rule=False)
        for name, member in rules.items():
            mid = self.conn.execute(
                "SELECT merchant_id FROM transactions WHERE name = %s",
                (name,)).fetchone()["merchant_id"]
            self.conn.execute(
                "INSERT INTO person_rules (kind, key, shares) VALUES "
                "('merchant', %s, %s)", (str(mid), Jsonb(
                    [{"member": member, "pct": 100}])))
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)
        change = self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
        if between is not None:
            between()
        r, ev = _events(lambda: self.c.post("/api/merchants/undo",
                                            json={"id": change}))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotEqual(*[self.conn.execute(
            "SELECT merchant_id FROM transactions WHERE name = %s", (n,)
        ).fetchone()["merchant_id"] for n in ("CORNER GYM",
                                               "NORTHWIND FITNESS")])
        self.assertLess(ev.index(PEOPLE), ev.index("write"), ev)

    # Undoing a merge: the restored store takes a copy of the rule the
    # store it left has today, wherever that store lives now; the store
    # it left keeps its rule; nothing is deleted or re-pointed.

    def test_undoing_a_merge_copies_the_survivors_rule_of_today(self):
        """Both had a rule; the merge turned the merged one off. Undone,
        the restored store follows the survivor's rule, which stays."""
        self._merge_then_undo({"CORNER GYM": self.sam,
                               "NORTHWIND FITNESS": self.alex})
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})

    def test_a_rule_the_merge_moved_stays_on_the_survivor_after_the_undo(self):
        self._merge_then_undo({"CORNER GYM": self.sam})
        self.assertEqual(self._who("CORNER GYM"), {(self.sam,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.sam,)})

    def test_a_rule_changed_on_the_survivor_since_is_what_the_restored_store_takes(self):
        self._merge_then_undo({"CORNER GYM": self.sam},
                              lambda: self._survivor_rule(self.alex))
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})

    def test_a_rule_added_to_the_survivor_after_a_merge_applies_to_the_restored_store(self):
        self._merge_then_undo({}, lambda: self._survivor_rule(self.alex))
        self.assertEqual(self._who("CORNER GYM"), {(self.alex,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.alex,)})

    def test_a_paused_survivor_rule_is_copied_paused(self):
        def pause():
            self._survivor_rule(self.alex)
            rid = self.conn.execute("SELECT id FROM person_rules"
                                    ).fetchone()["id"]
            r = self.c.post(f"/api/people/rules/{rid}/enabled",
                            json={"enabled": False})
            self.assertEqual(r.status_code, 200, r.text)
        self._merge_then_undo({}, pause)
        rows = self.conn.execute(
            "SELECT enabled FROM person_rules ORDER BY created_at").fetchall()
        self.assertEqual([r["enabled"] for r in rows], [False, False])
        self.assertEqual(self._who("CORNER GYM"), {("None",)})

    def test_no_rule_on_the_survivor_gives_the_restored_store_none(self):
        self._merge_then_undo({})
        self.assertEqual(self._who("CORNER GYM"), {("None",)})
        self.assertFalse(self.conn.execute(
            "SELECT 1 FROM person_rules").fetchone())

    def test_an_old_journal_of_person_rules_is_ignored(self):
        """A rename journalled by an earlier build carries a list of the
        person rules it moved; undo reads none of it."""
        def old_build():
            self.conn.execute(
                "UPDATE merchant_renames SET rules = %s",
                (Jsonb({"people": {"olds": ["x"], "rules": [
                    {"id": str(uuid.uuid4()), "before": None,
                     "after": None}], "survivor": "x"}}),))
        self._merge_then_undo({"NORTHWIND FITNESS": self.sam}, old_build)
        self.assertEqual(self._who("CORNER GYM"), {(self.sam,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.sam,)})

    def test_undo_follows_the_survivor_into_a_later_fold(self):
        """The survivor was folded into another store after the merge (a
        nightly fold): the restored store takes that store's rule."""
        robin = people.add(self.conn, "Robin")["id"]
        add_txn(self.conn, TODAY, 11.0, "THIRD PLACE CLUB",
                primary="PERSONAL_CARE")
        from oikonome.engine import merchant_identity
        merchant_identity.resolve(self.conn)

        def folded():
            nf, third = (self.conn.execute(
                "SELECT merchant_id FROM transactions WHERE name = %s",
                (n,)).fetchone()["merchant_id"]
                for n in ("NORTHWIND FITNESS", "THIRD PLACE CLUB"))
            self.conn.execute("INSERT INTO person_rules (kind, key, shares) "
                              "VALUES ('merchant', %s, %s)", (str(third),
                                  Jsonb([{"member": robin, "pct": 100}])))
            self.conn.execute("UPDATE merchants SET merged_into = %s WHERE "
                              "id = %s", (third, nf))
        self._merge_then_undo({"CORNER GYM": self.sam}, folded)
        self.assertEqual(self._who("CORNER GYM"), {(robin,)})

    def _chain(self):
        """CORNER GYM (Sam) into Northwind, then Northwind into a third
        store with its own rule (Alex): the journal ids, oldest first."""
        from oikonome.engine import merchant_dedup, merchant_identity
        display, target, mid = _two_merchants(self.conn, rule=False)
        add_txn(self.conn, TODAY, 11.0, "THIRD PLACE CLUB",
                primary="PERSONAL_CARE")
        merchant_identity.resolve(self.conn)
        third = self.conn.execute(
            "SELECT m.id, m.name FROM merchants m JOIN transactions t ON "
            "t.merchant_id = m.id WHERE t.name = 'THIRD PLACE CLUB'"
        ).fetchone()
        for key, member in ((mid, self.sam), (third["id"], self.alex)):
            self.conn.execute("INSERT INTO person_rules (kind, key, shares) "
                              "VALUES ('merchant', %s, %s)", (str(key),
                                  Jsonb([{"member": member, "pct": 100}])))
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, target, third["name"])
        return [r["id"] for r in self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id")]

    def test_chained_merges_undone_one_string_at_a_time_follow_todays_rules(self):
        first, *second = self._chain()
        self.assertEqual(len(second), 2)
        for change in reversed(second):
            r = self.c.post("/api/merchants/undo", json={"id": change})
            self.assertEqual(r.status_code, 200, r.text)
        r = self.c.post("/api/merchants/undo", json={"id": first})
        self.assertEqual(r.status_code, 200, r.text)
        for name in ("CORNER GYM", "NORTHWIND FITNESS", "THIRD PLACE CLUB"):
            self.assertEqual(self._who(name), {(self.alex,)}, name)

    def _two_strings(self):
        from oikonome.engine import merchant_dedup, merchant_identity
        display, target, mid = _two_merchants(self.conn, rule=False)
        add_txn(self.conn, TODAY, 8.0, "CORNER GYM #0042",
                primary="PERSONAL_CARE")
        merchant_dedup.apply(self.conn)
        merchant_identity.resolve(self.conn)
        self.assertEqual(len(merchant_dedup.raw_strings_for(
            self.conn, display)), 2)
        self.conn.execute("INSERT INTO person_rules (kind, key, shares) "
                          "VALUES ('merchant', %s, %s)", (str(mid), Jsonb(
                              [{"member": self.sam, "pct": 100}])))
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, display, target)
        return [r["id"] for r in self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id")]

    def _undo_two(self, order):
        for change in order(self._two_strings()):
            r = self.c.post("/api/merchants/undo", json={"id": change})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self._who("CORNER GYM") | self._who(
                "CORNER GYM #0042"), {(self.sam,)})
        self.assertEqual(self._who("NORTHWIND FITNESS"), {(self.sam,)})
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM person_rules WHERE enabled"
        ).fetchone()["n"], 2)

    def test_two_strings_undone_oldest_first_both_take_the_survivors_rule(self):
        self._undo_two(lambda x: x)

    def test_two_strings_undone_newest_first_both_take_the_survivors_rule(self):
        self._undo_two(lambda x: list(reversed(x)))

    def test_a_reviewed_name_map_moving_a_string_keeps_its_person(self):
        from oikonome.engine import merchant_dedup
        _display, target, mid = _two_merchants(self.conn)
        raw = self.conn.execute(
            "SELECT raw_merchant FROM merchant_canonical WHERE merchant_id "
            "= %s LIMIT 1", (mid,)).fetchone()["raw_merchant"]
        self.conn.execute("UPDATE person_rules SET shares = %s",
                          (Jsonb([{"member": self.sam, "pct": 100}]),))
        # the reviewed map names the other merchant: the string moves
        _, ev = _events(lambda: merchant_dedup.load_llm_map(
            self.conn, {raw: target}))
        self.assertNotEqual(self.conn.execute(
            "SELECT merchant_id FROM transactions WHERE name = 'CORNER GYM'"
        ).fetchone()["merchant_id"], mid)
        self.assertTrue(self._sam_decides("CORNER GYM"))
        self.assertIn(PEOPLE, ev)


class EveryWriterInTheOneOrder(_Household):
    """Rule 1 over the whole list: every writer of a person's id with a
    fixture here asks for its locks in the one order, the people lock
    among them, and takes the people lock before it writes or locks any
    row."""

    def _check(self, label, call, *, ok=(200,), pairing=False):
        r, txns = _events(call, by_txn=True)
        status = getattr(r, "status_code", None)
        if status is not None:
            self.assertIn(status, ok, (label, getattr(r, "text", "")))
        took = [ev for ev in txns if PEOPLE in ev]
        self.assertTrue(took, (label, txns))
        for ev in txns:
            # a lock already held is taken again at no cost (re-entrant)
            ranks = list(dict.fromkeys(e for e in ev if e != "write"))
            self.assertEqual(ranks, sorted(ranks), (label, ev))
        for ev in took:
            if "write" in ev:
                self.assertLess(ev.index(PEOPLE), ev.index("write"),
                                (label, ev))
            if pairing:
                ranks = [e for e in ev if e != "write"]
                self.assertIn(2, ranks, (label, ev))
                self.assertLess(ranks.index(2), ranks.index(PEOPLE), label)
        return r

    def test_every_writer_takes_its_locks_in_the_one_order(self):
        from oikonome.engine import merchant_dedup, merchant_identity
        from oikonome.sync import adopt, base, reanchor
        c, t = self.c, self.t
        parts = {"parts": [{"category": "PERSONAL_CARE", "amount": 20},
                           {"category": "TRAVEL", "amount": 10}]}
        # the charge doors and the split door
        self._check("split", lambda: c.put(f"/api/transactions/{t}/split",
                                           json=parts), pairing=True)
        self._check("line edit", lambda: c.post(
            f"/api/transactions/{t}/people",
            json={"line": 1, "member": self.sam}), pairing=True)
        self._check("line clear", lambda: c.delete(
            f"/api/transactions/{t}/people?line=1"), pairing=True)
        self._check("charge", lambda: c.post(
            f"/api/transactions/{t}/people", json={"member": self.sam}),
            pairing=True)
        self._check("old charge owner", lambda: c.post(
            f"/api/transactions/{t}/owner", json={"owner": "Alex"}),
            pairing=True)
        self._check("old account owner", lambda: c.post(
            "/api/accounts/card/owner", json={"owner": "Sam"}))
        # the merchant doors: identity before people
        display, target, mid = _two_merchants(self.conn)
        self._check("rule on a merchant", lambda: c.post(
            "/api/people/rules", json={"kind": "merchant", "key": str(mid),
                                       "member": self.alex}))
        self._check("merchant rename", lambda: c.post(
            "/api/merchants/rename", json={"display": display, "to": target}))
        change = self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
        self._check("merchant undo", lambda: c.post(
            "/api/merchants/undo", json={"id": change}))
        self._check("merchant merge", lambda: c.post(
            "/api/merchants/merge", json={"pid": "1", "action": "reject"}),
            ok=(400, 409))
        raw = self.conn.execute(
            "SELECT raw_merchant FROM merchant_canonical LIMIT 1"
        ).fetchone()["raw_merchant"]
        self._check("name map", lambda: merchant_dedup.load_llm_map(
            self.conn, {raw: "Invented Gym Co"}))
        self._check("re-resolve", lambda: merchant_identity
                    .re_resolve_recleaned(self.conn, {raw: mid}))
        # the machine paths that move a charge and its people
        twin = add_txn(self.conn, TODAY, 30.0, "CORNER GYM",
                       primary="PERSONAL_CARE")
        self.conn.execute("UPDATE transactions SET people_override = %s "
                          "WHERE id = %s", (_one(self.sam), twin))
        self._check("twin retire", lambda: adopt._retire_twin(
            self.conn, t, twin), pairing=True)
        self._check("re-anchor carry", lambda: reanchor.carry(
            self.conn, twin, t), pairing=True)
        # a feed's page settling a hold, through the page's own
        # transaction: it writes rows, so the people lock comes first
        from oikonome.sync.base import Transaction
        hold = "feed:hold1"
        base.upsert_transactions(self.conn, [Transaction(
            id=hold, account_id="card", date=TODAY, amount=18.0,
            name="CORNER GYM", pending=True, raw={})])
        self.conn.execute("UPDATE transactions SET people_override = %s "
                          "WHERE id = %s", (_one(self.alex), hold))
        posted = "feed:post1"
        self._check("a page settling a hold", lambda: base
                    .upsert_transactions(self.conn, [Transaction(
                        id=posted, account_id="card", date=TODAY,
                        amount=18.0, name="CORNER GYM",
                        raw={"pending_transaction_id": hold})]),
                    pairing=True)
        self.assertEqual(self.conn.execute(
            "SELECT people_override FROM transactions WHERE id = %s",
            (posted,)).fetchone()["people_override"],
            [{"member": self.alex, "pct": 100}])
        gone = add_txn(self.conn, TODAY, 5.0, "CORNER GYM")
        self._check("a feed's removal", lambda: base.mark_removed(
            self.conn, [gone]), pairing=True)
        stale = add_txn(self.conn, TODAY, 6.0, "CORNER GYM", pending=1,
                        txn_id="feed:stale1")
        self._check("a vanished hold", lambda: base
                    .reconcile_vanished_pendings(
                        self.conn, ["card"], set(), "feed:",
                        TODAY - dt.timedelta(days=30)), pairing=True)
        self.assertEqual(self.conn.execute(
            "SELECT removed FROM transactions WHERE id = %s", (stale,)
        ).fetchone()["removed"], 1)
        self._check("re-id rows", lambda: adopt.rewrite_txn_ids(
            self.conn, [(posted, "reid-" + posted)]), pairing=True)
        self._check("account merge", lambda: adopt._merge_one(
            self.conn, {"id": "gone-a"}, {"id": "gone-b"}), pairing=True)
        self._check("stale split sweep", lambda: __import__(
            "oikonome.engine.splits", fromlist=["x"]).drop_stale(self.conn))
        add_txn(self.conn, TODAY, 9.0, "CORNER SHOP", primary="Invented Hobby")
        self._check("category rename", lambda: c.post(
            "/api/categories/rename",
            json={"old": "Invented Hobby", "new": "Invented Craft"}))
        self._check("old labels", lambda: people.overrides_as_edits(
            self.conn))

    def test_a_relink_takes_the_people_lock_before_the_settings_row(self):
        from oikonome.sync import adopt
        conn = self.conn
        conn.execute("INSERT INTO items (id, aggregator, institution_id, "
                     "institution_name, status) VALUES ('old-item', 'plaid',"
                     " 'ins_1', 'Acme Bank', 'restored')")
        conn.execute("INSERT INTO accounts (id, item_id, name, type, mask, "
                     "default_member_id, default_member_set_at) VALUES "
                     "('old-chk', 'old-item', 'Checking', 'depository', "
                     "'1234', %s, now())", (self.sam,))
        conn.execute("INSERT INTO items (id, aggregator, institution_id, "
                     "institution_name, status, access_token) VALUES "
                     "('new-item', 'plaid', 'ins_1', 'Acme Bank', 'ok', "
                     "'live-token')")
        add_txn(conn, dt.date(2026, 6, 1), 10.0, "COFFEE", account="old-chk")
        self._check("relink", lambda: adopt.adopt_accounts(
            conn, item_id="new-item", institution_id="ins_1",
            institution_name="Acme Bank",
            incoming=[{"account_id": "new-chk", "mask": "1234",
                       "type": "depository"}]), pairing=True)
        self.assertEqual(str(conn.execute(
            "SELECT default_member_id FROM accounts WHERE id = 'new-chk'"
        ).fetchone()["default_member_id"]), self.sam)

    def test_a_numbered_accounts_re_key_takes_the_people_lock_before_its_rows(self):
        from oikonome.sync import base
        from .test_reimport_into_a_rekeyed_numbered_account_adds_nothing \
            import _seed
        from .util import write_config
        old = "manual:visa-4111-1111-1111-1111"        # a test card number
        write_config(self.conn)
        _seed(self.conn, old, "Card")
        self.conn.execute("UPDATE accounts SET default_member_id = %s, "
                          "default_member_set_at = now() WHERE id = %s",
                          (self.sam, old))
        moved = self._check("account re-key", lambda: base
                            .rekey_numbered_accounts(self.conn),
                            pairing=True)
        self.assertEqual(str(self.conn.execute(
            "SELECT default_member_id FROM accounts WHERE id = %s",
            (moved[old],)).fetchone()["default_member_id"]), self.sam)


if __name__ == "__main__":
    unittest.main()
