"""A contribution, draw or distribution recorded by hand and an owner
transfer of the same direction and amount dated a few days apart are
taken to be the same money until the person says otherwise, and the
person is asked (specs/business-books.md, "A contribution recorded by
hand and the transfer it may be").

Until the answer every figure is already what "Same money" leaves: a hand
record beside an open transfer counts once, and a hand record beside a
transfer already recorded with the button counts in place of the
button's record. "Other money" counts both and is never asked again.
"""
import datetime as dt
import os
import threading
import unittest
import uuid

import psycopg

from oikonome.db import tenancy
from oikonome.engine import books, budget, entities, equity, selfemploy
from oikonome.sync import base, reanchor

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

TODAY = dt.date(2026, 11, 20)


class _Books(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"pair-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.accts: dict = {}
        self.ent, self.acct = self._business()

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _business(self):
        acct = f"b{uuid.uuid4().hex[:6]}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Checking',"
            "'depository','checking',0)", (acct,))
        ent = entities.create_entity(
            self.conn, name=f"Example Works {acct}",
            structure="single_member_llc",
            business_start_date="2025-01-01")["id"]
        entities.assign_account(self.conn, acct, ent)
        self.accts[ent] = acct
        return ent, acct

    def _in(self, day, amount, ent=None):
        return add_txn(self.conn, day, -amount, "Transfer from Household",
                       account=self.accts[ent or self.ent],
                       primary="TRANSFER_IN")

    def _out(self, day, amount, ent=None):
        return add_txn(self.conn, day, amount, "Transfer to Household",
                       account=self.accts[ent or self.ent],
                       primary="TRANSFER_OUT")

    def _hand(self, kind, amount, day, ent=None, **kw):
        return equity.record_by_hand(self.conn, ent or self.ent, kind=kind,
                                     amount=amount, date=day.isoformat(),
                                     **kw)

    def _press(self, txn, ent=None):
        return equity.record_owner_transfer(self.conn, ent or self.ent, txn)

    def _cap(self, ent=None):
        return equity.capital_summary(self.conn, ent or self.ent,
                                      today=TODAY)

    def _transfers(self, ent=None):
        return {t["txn_id"]: t for t in books.owner_transfers(
            books.entity_transactions(self.conn, ent or self.ent))}

    def _answer(self, mid, txn, expect, answer, ent=None):
        return equity.answer_owner_pairing(self.conn, ent or self.ent, mid,
                                           txn, expect, answer)

    def _movements(self, ent=None):
        return {m["id"]: m for m in
                equity.list_movements(self.conn, ent or self.ent)}


class WorkedExamples(_Books):

    def test_a_laptop_given_in_kind_is_not_taken_for_a_later_transfer(self):
        laptop = self._hand("contribution", 1240.0, dt.date(2026, 5, 6))
        txn = self._in(dt.date(2026, 5, 9), 1240.0)
        cover = self._transfers()[txn]["owner_covered"]
        self.assertEqual(cover["movement_id"], laptop["id"])
        self.assertEqual(self._cap()["contributions"], 1240.0)
        got = self._answer(laptop["id"], txn, "covers", "separate")
        self.assertEqual(got["recorded"]["txn_id"], txn)
        self.assertEqual(self._cap()["contributions"], 2480.0)
        self.assertEqual(self._transfers()[txn]["owner_recorded"],
                         "contribution")
        self.assertTrue(self._movements()[laptop["id"]]["stands_alone"])
        # never matched to a transfer again
        later = self._in(dt.date(2026, 5, 7), 1240.0)
        self.assertIsNone(self._transfers()[later]["owner_covered"])
        self.assertEqual(self._cap()["questions"], 0)

    def test_a_transfer_recorded_then_typed_again_counts_once(self):
        txn = self._in(dt.date(2026, 6, 11), 1585.0)
        pressed = self._press(txn)
        typed = self._hand("contribution", 1585.0, dt.date(2026, 6, 11))
        self.assertEqual(typed["pairing"]["state"], "repeats")
        self.assertEqual(typed["pairing"]["txn_id"], txn)
        self.assertEqual(self._cap()["contributions"], 1585.0)
        got = self._answer(typed["id"], txn, "repeats", "same")
        self.assertEqual(got["removed"], pressed["id"])
        left = self._movements()
        self.assertEqual(list(left), [typed["id"]])
        self.assertEqual(left[typed["id"]]["txn_id"], txn)
        self.assertEqual(self._cap()["contributions"], 1585.0)

        # the same, answered the other way, on a business of its own
        ent, _ = self._business()
        txn2 = self._in(dt.date(2026, 6, 11), 1585.0, ent)
        self._press(txn2, ent)
        typed2 = self._hand("contribution", 1585.0, dt.date(2026, 6, 11),
                            ent)
        self._answer(typed2["id"], txn2, "repeats", "separate", ent)
        self.assertEqual(self._cap(ent)["contributions"], 3170.0)
        self.assertEqual(self._cap(ent)["questions"], 0)

    def test_the_typed_distribution_naming_a_spouse_is_the_one_kept(self):
        entities.add_member(self.conn, self.ent, member_name="Pat",
                            ownership_pct=70, is_household=True)
        spouse = entities.add_member(self.conn, self.ent,
                                     member_name="Sam",
                                     ownership_pct=30)["id"]
        before = self._cap()["household_capital"]
        txn = self._out(dt.date(2026, 7, 14), 2650.0)
        self._press(txn)
        typed = self._hand("distribution", 2650.0, dt.date(2026, 7, 14),
                           member_id=spouse)
        self.assertEqual(typed["pairing"]["state"], "repeats")

        def figures():
            c = self._cap()
            return c["draws"], c["distributions"], c["household_capital"]
        self.assertEqual(figures(), (0.0, 2650.0, before))
        self._answer(typed["id"], txn, "repeats", "same")
        self.assertEqual(figures(), (0.0, 2650.0, before))
        (kept,) = self._movements().values()
        self.assertEqual((kept["id"], kept["kind"], kept["member_id"],
                          kept["txn_id"]),
                         (typed["id"], "distribution", spouse, txn))

    def test_a_contribution_typed_before_its_transfer_posts_is_asked_once(
            self):
        me = entities.add_member(self.conn, self.ent, member_name="Pat",
                                 ownership_pct=100, is_household=True)["id"]
        typed = self._hand("contribution", 2310.0, dt.date(2026, 8, 3),
                           member_id=me, note="seed money")
        txn = self._in(dt.date(2026, 8, 5), 2310.0)
        self.assertEqual(self._transfers()[txn]["owner_covered"]
                         ["movement_id"], typed["id"])
        self._answer(typed["id"], txn, "covers", "same")
        m = self._movements()[typed["id"]]
        self.assertEqual((m["txn_id"], m["date"], m["member_id"], m["note"]),
                         (txn, "2026-08-03", me, "seed money"))
        self.assertEqual(self._cap()["questions"], 0)
        # the bank re-numbers the transfer: the link travels with it
        self.assertEqual(base.mark_removed(self.conn, [txn]), 1)
        twin = self._in(dt.date(2026, 8, 5), 2310.0)
        self.assertIsNotNone(reanchor.carry(self.conn, txn, twin))
        self.assertEqual(self._movements()[typed["id"]]["txn_id"], twin)
        # another transfer of the same amount is not asked about
        other = self._in(dt.date(2026, 8, 4), 2310.0)
        self.assertIsNone(self._transfers()[other]["owner_covered"])
        self.assertEqual(self._cap()["contributions"], 2310.0)

    def test_a_draw_typed_beside_its_recorded_transfer_counts_once_in_each_year(
            self):
        from oikonome.web import api
        txn = self._out(dt.date(2026, 1, 1), 2780.0)
        self._press(txn)
        typed = self._hand("draw", 2780.0, dt.date(2025, 12, 29))
        self.assertEqual(typed["pairing"]["state"], "repeats")

        def figures():
            lifetime = books.entity_transactions(self.conn, self.ent, None)
            year = api._year_end_sheet(self.conn, self.ent, 2025, TODAY,
                                       lifetime)
            return year["capital_account"], self._cap()["draws"]
        self.assertEqual(figures(), (-2780.0, 2780.0))
        self._answer(typed["id"], txn, "repeats", "same")
        self.assertEqual(figures(), (-2780.0, 2780.0))


class OlderPhone(unittest.TestCase):
    """The Owner equity doors as a client calls them."""

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from fastapi.testclient import TestClient
        from oikonome.web.app import app
        cls.client = TestClient(app)
        cls.client.post("/api/signup", data={
            "email": f"pair-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            seed_accounts(conn)
        finally:
            conn.close()

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(self.conn.close)
        r = self.client.post("/api/business/entities", json={
            "name": f"Example Kiln Works {uuid.uuid4().hex[:4]}",
            "structure": "single_member_llc"})
        self.assertEqual(r.status_code, 200, r.text)
        self.ent = r.json()["id"]
        self.acct = f"b{uuid.uuid4().hex[:6]}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Checking',"
            "'depository','checking',0)", (self.acct,))
        entities.assign_account(self.conn, self.acct, self.ent)
        self.txn = add_txn(self.conn, dt.date(2026, 9, 21), -715.0,
                           "Transfer from Household", account=self.acct,
                           primary="TRANSFER_IN")

    def _record(self):
        # the shape every older client sends
        r = self.client.post(f"/api/business/entities/{self.ent}/equity",
                             json={"kind": "contribution", "amount": 715,
                                   "date": "2026-09-19"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_an_older_phone_still_records_by_hand(self):
        got = self._record()
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM equity_movement WHERE id = %s",
            (got["id"],)).fetchone()["n"], 1)
        # and the rule holds meanwhile: the transfer is asked about
        self.assertEqual(got["pairing"]["state"], "covers")
        page = self.client.get(
            f"/api/business/entities/{self.ent}/equity").json()
        self.assertEqual(page["capital"]["questions"], 1)
        self.assertEqual(page["movements"][0]["pairing"]["txn_id"], self.txn)

    def test_the_button_on_an_asked_transfer_says_what_to_do(self):
        got = self._record()
        r = self.client.post(
            f"/api/business/entities/{self.ent}/owner-transfer",
            json={"txn_id": self.txn})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("Update the app to answer, or delete that one first",
                      r.json()["detail"])
        self.assertEqual(r.json()["pairing"]["movement_id"], got["id"])

    def test_the_button_waiting_for_the_pairing_lock_holds_no_business_row(
            self):
        """One order for every writer: the pairing lock, then the
        business row. A press that held the business while it waited
        for the lock would deadlock with a delete-forever, which holds
        the lock and waits for the business."""
        holder = tenancy.tenant_connect(self.tid)
        self.addCleanup(holder.close)
        got = {}

        def press():
            got["r"] = self.client.post(
                f"/api/business/entities/{self.ent}/owner-transfer",
                json={"txn_id": self.txn})
        tx = holder.transaction()
        tx.__enter__()
        reanchor.hold_pairing_lock(holder)
        th = threading.Thread(target=press)
        th.start()
        try:
            th.join(1.5)
            self.assertTrue(th.is_alive(), got)      # waiting on the lock
            # what a delete-forever takes last, under the same lock
            with self.conn.transaction():
                self.conn.execute(
                    "SELECT 1 FROM business_entity WHERE id = %s"
                    " FOR UPDATE NOWAIT", (self.ent,))
        except psycopg.errors.LockNotAvailable:
            self.fail("the press holds the business row while it waits "
                      "for the pairing lock")
        finally:
            tx.__exit__(None, None, None)
            th.join(10)
        self.assertEqual(got["r"].status_code, 200, got["r"].text)

    def test_money_typed_again_by_an_older_phone_is_counted_once(self):
        first = self._record()
        url = (f"/api/business/entities/{self.ent}/equity/{first['id']}"
               "/pairing")
        r = self.client.post(url, json={"txn_id": self.txn,
                                        "expect": "covers", "answer": "same"})
        self.assertEqual(r.status_code, 200, r.text)
        # the older phone types the same money again and reads nothing
        # but the status
        self._record()
        page = self.client.get(
            f"/api/business/entities/{self.ent}/equity").json()
        self.assertEqual(page["capital"]["contributions"], 715.0)
        self.assertEqual(page["capital"]["questions"], 1)

    def test_an_answer_naming_another_record_is_refused_at_the_door(self):
        url = f"/api/business/entities/{self.ent}/equity"
        pressed = self.client.post(
            f"/api/business/entities/{self.ent}/owner-transfer",
            json={"txn_id": self.txn}).json()
        typed = self._record()
        self.assertEqual(typed["pairing"]["recorded_id"], pressed["id"])
        r = self.client.post(f"{url}/{typed['id']}/pairing", json={
            "txn_id": self.txn, "expect": "repeats", "answer": "same",
            "recorded_id": str(uuid.uuid4())})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["pairing"]["recorded_id"], pressed["id"])
        r = self.client.post(f"{url}/{typed['id']}/pairing", json={
            "txn_id": self.txn, "expect": "repeats", "answer": "same",
            "recorded_id": pressed["id"].upper()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["removed"], pressed["id"])

    def test_a_stale_answer_through_the_door_is_refused_with_the_question(
            self):
        got = self._record()
        url = f"/api/business/entities/{self.ent}/equity/{got['id']}/pairing"
        r = self.client.post(url, json={"txn_id": self.txn,
                                        "expect": "repeats",
                                        "answer": "same"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["pairing"]["state"], "covers")
        r = self.client.post(url, json={"txn_id": self.txn,
                                        "expect": "covers",
                                        "answer": "same"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["movement"]["txn_id"], self.txn)


class TheRuleHolds(_Books):

    def test_a_stale_answer_changes_nothing(self):
        # the hand record was deleted meanwhile
        gone = self._hand("contribution", 905.0, dt.date(2026, 4, 7))
        t1 = self._in(dt.date(2026, 4, 8), 905.0)
        equity.delete_movement(self.conn, gone["id"], self.ent)
        with self.assertRaises(equity.PairingChanged) as e:
            self._answer(gone["id"], t1, "covers", "same")
        self.assertIsNone(e.exception.pairing)

        # the transfer was recorded meanwhile: it is now a repeat
        typed = self._hand("contribution", 905.0, dt.date(2026, 4, 7))
        equity.record_movement(self.conn, self.ent, kind="contribution",
                               amount=905.0, date="2026-04-08", txn_id=t1)
        before = self._movements()
        with self.assertRaises(equity.PairingChanged) as e:
            self._answer(typed["id"], t1, "covers", "same")
        self.assertEqual(e.exception.pairing["state"], "repeats")
        self.assertEqual(self._movements(), before)

        # the transfer's record was deleted meanwhile: open again
        rec = next(m for m in before.values() if m["txn_id"] == t1)
        equity.delete_movement(self.conn, rec["id"], self.ent)
        before = self._movements()
        with self.assertRaises(equity.PairingChanged) as e:
            self._answer(typed["id"], t1, "repeats", "same")
        self.assertEqual(e.exception.pairing["state"], "covers")
        self.assertEqual(self._movements(), before)

        # a transfer that is not the one paired
        t2 = self._in(dt.date(2026, 4, 20), 905.0)
        with self.assertRaises(equity.PairingChanged):
            self._answer(typed["id"], t2, "covers", "same")
        self.assertEqual(self._movements(), before)

    def test_an_answer_and_a_record_at_once_end_as_some_order(self):
        txn = self._in(dt.date(2026, 3, 16), 488.0)
        first = self._hand("contribution", 488.0, dt.date(2026, 3, 16))
        other = tenancy.tenant_connect(self.tid)
        self.addCleanup(other.close)
        tx = other.transaction()
        tx.__enter__()
        second = equity.record_by_hand(other, self.ent, kind="contribution",
                                       amount=488.0, date="2026-03-16")
        got = {}

        def answer():
            try:
                got["r"] = self._answer(first["id"], txn, "covers", "same")
            except Exception as e:                       # noqa: BLE001
                got["r"] = e
        th = threading.Thread(target=answer)
        th.start()
        th.join(1.5)
        self.assertTrue(th.is_alive(), got)     # waiting on the record
        tx.__exit__(None, None, None)
        th.join(10)
        self.assertEqual(got["r"]["movement"]["txn_id"], txn)
        # the second record repeats the transfer the first now records,
        # and the two count once until that is answered too
        self.assertEqual(set(self._movements()), {first["id"], second["id"]})
        self.assertEqual(self._cap()["contributions"], 488.0)
        self.assertEqual(self._cap()["questions"], 1)

    def test_a_pressed_draw_on_a_withdrawn_transfer_stops_counting(self):
        txn = self._out(dt.date(2026, 9, 8), 1960.0)
        self._press(txn)
        self.assertEqual(base.mark_removed(self.conn, [txn]), 1)
        self.conn.execute(
            "UPDATE transactions SET raw = raw || jsonb_build_object("
            "%s::text, now()) WHERE id = %s",
            (budget.FEED_REMOVED_KEY, txn))
        typed = self._hand("draw", 1960.0, dt.date(2026, 9, 8))
        self.assertEqual(self._cap()["draws"], 1960.0)
        # the bank brings the transfer back re-numbered: its draw comes
        # with it, and the pair is a question again
        twin = self._out(dt.date(2026, 9, 8), 1960.0)
        self.assertIsNotNone(reanchor.carry(self.conn, txn, twin))
        self.assertEqual(self._cap()["draws"], 1960.0)
        self.assertEqual(equity.movement_pairing(
            self.conn, self.ent, typed["id"])["state"], "repeats")

    def _three_kinds(self):
        """A business with a pair of each kind and one standing alone."""
        entities.add_member(self.conn, self.ent, member_name="Pat",
                            ownership_pct=100, is_household=True)
        t_open = self._in(dt.date(2026, 2, 3), 410.0)
        covers = self._hand("contribution", 410.0, dt.date(2026, 2, 2))
        t_rec = self._in(dt.date(2026, 2, 17), 530.0)
        self._press(t_rec)
        repeats = self._hand("contribution", 530.0, dt.date(2026, 2, 18))
        self._hand("contribution", 315.0, dt.date(2026, 2, 24))
        self.conn.execute("UPDATE equity_movement SET stands_alone = true"
                          " WHERE amount = 315")
        return (covers, t_open), (repeats, t_rec)

    def test_every_capital_reader_counts_the_same_movements(self):
        from oikonome.web import api
        self._three_kinds()
        far = dt.date(2100, 1, 1)
        cap = equity.capital_summary(self.conn, self.ent, today=far)
        sheet = api._year_end_sheet(
            self.conn, self.ent, 2099, far,
            books.entity_transactions(self.conn, self.ent, None))
        self.assertEqual(cap["contributions"], 1255.0)
        self.assertEqual(cap["capital_balance"], 1255.0)
        self.assertEqual(cap["household_capital"], 1255.0)
        self.assertEqual(sheet["capital_account"], 1255.0)

    def test_the_business_card_counts_the_questions(self):
        (covers, t_open), (repeats, t_rec) = self._three_kinds()
        self.assertEqual(self._cap()["questions"], 2)
        self._answer(covers["id"], t_open, "covers", "same")
        self._answer(repeats["id"], t_rec, "repeats", "separate")
        self.assertEqual(self._cap()["questions"], 0)

    def test_the_balance_sheet_says_a_match_waits_for_an_answer(self):
        line = ("1 owner transfer is taken to be money recorded by hand "
                "for a nearby day — answer under Owner equity.")
        t = self._in(dt.date(2026, 10, 5), 366.0)
        self.assertNotIn(line, selfemploy.balance_sheet(
            self.conn, self.ent)["reconcile"])
        typed = self._hand("contribution", 366.0, dt.date(2026, 10, 6))
        self.assertIn(line, selfemploy.balance_sheet(
            self.conn, self.ent)["reconcile"])
        self._answer(typed["id"], t, "covers", "same")
        self.assertNotIn(line, selfemploy.balance_sheet(
            self.conn, self.ent)["reconcile"])


class WhatIsNeverAsked(_Books):

    def test_a_transfer_another_business_recorded_is_not_asked_about(self):
        other, other_acct = self._business()
        txn = self._out(dt.date(2026, 6, 2), 740.0, other)
        self._press(txn, other)
        # the account moves to this business afterwards
        entities.assign_account(self.conn, other_acct, self.ent)
        self.accts[self.ent] = other_acct
        typed = self._hand("draw", 740.0, dt.date(2026, 6, 2))
        self.assertIsNone(typed["pairing"])
        got = self._transfers()[txn]
        self.assertIsNone(got["owner_covered"])
        self.assertIsNone(got["owner_repeated"])
        self.assertEqual(self._cap()["questions"], 0)
        with self.assertRaises(equity.PairingChanged):
            self._answer(typed["id"], txn, "covers", "same")

    def test_a_clash_met_under_the_lock_is_refused_not_a_crash(self):
        from unittest import mock
        other, other_acct = self._business()
        txn = self._out(dt.date(2026, 6, 2), 740.0, other)
        self._press(txn, other)
        entities.assign_account(self.conn, other_acct, self.ent)
        self.accts[self.ent] = other_acct
        # as if the other business's record landed after the pair was read
        with mock.patch.object(books, "settled_transfers",
                               return_value=(set(), set())):
            typed = self._hand("draw", 740.0, dt.date(2026, 6, 2))
            with self.assertRaises(equity.FrontedExpenseConflict) as e:
                self._answer(typed["id"], txn, "covers", "same")
        self.assertIn("recorded for another business", str(e.exception))
        self.assertIsNone(self._movements()[typed["id"]]["txn_id"])

    def test_a_hand_record_of_an_open_transfer_is_not_drawn_to_a_recorded_one(
            self):
        pressed = self._in(dt.date(2026, 3, 2), 1060.0)
        self._press(pressed)
        open_ = self._in(dt.date(2026, 3, 4), 1060.0)
        typed = self._hand("contribution", 1060.0, dt.date(2026, 3, 2))
        got = self._transfers()
        self.assertEqual(got[open_]["owner_covered"]["movement_id"],
                         typed["id"])
        self.assertIsNone(got[pressed]["owner_repeated"])
        self.assertEqual(self._cap()["contributions"], 2 * 1060.0)
        self.assertEqual(books.unrecorded_owner_money(
            books.entity_transactions(self.conn, self.ent)), 0.0)
        # a tie in days goes to the open transfer too
        pressed2 = self._in(dt.date(2026, 4, 6), 455.0)
        self._press(pressed2)
        open2 = self._in(dt.date(2026, 4, 8), 455.0)
        typed2 = self._hand("contribution", 455.0, dt.date(2026, 4, 7))
        got = self._transfers()
        self.assertEqual(got[open2]["owner_covered"]["movement_id"],
                         typed2["id"])
        self.assertIsNone(got[pressed2]["owner_repeated"])

    def test_a_confirmed_pair_is_not_reopened_by_a_later_hand_record(self):
        me = entities.add_member(self.conn, self.ent, member_name="Pat",
                                 ownership_pct=100, is_household=True)["id"]
        txn = self._in(dt.date(2026, 5, 12), 625.0)
        first = self._hand("contribution", 625.0, dt.date(2026, 5, 12),
                           member_id=me, note="opening money")
        self._answer(first["id"], txn, "covers", "same")
        kept = self._movements()[first["id"]]
        later = self._hand("contribution", 625.0, dt.date(2026, 5, 13))
        # the later one is the question, and the one left out meanwhile
        self.assertEqual(later["pairing"]["state"], "repeats")
        self.assertTrue(later["pairing"]["recorded_confirmed"])
        self.assertEqual(self._cap()["contributions"], 625.0)
        self.assertEqual(self._cap()["household_capital"], 625.0)
        got = self._answer(later["id"], txn, "repeats", "same")
        self.assertEqual(got["removed"], later["id"])
        self.assertEqual(self._movements(), {first["id"]: kept})
        self.assertEqual(self._cap()["contributions"], 625.0)
        self.assertEqual(self._cap()["questions"], 0)

    def test_money_typed_again_after_same_is_asked_not_counted_twice(self):
        txn = self._in(dt.date(2026, 10, 14), 1530.0)
        first = self._hand("contribution", 1530.0, dt.date(2026, 10, 12))
        self._answer(first["id"], txn, "covers", "same")
        again = self._hand("contribution", 1530.0, dt.date(2026, 10, 13))
        self.assertEqual(again["pairing"]["state"], "repeats")
        self.assertEqual(self._cap()["contributions"], 1530.0)
        self.assertEqual(self._cap()["questions"], 1)
        # "other money" keeps both, and the confirmed link never moves
        self._answer(again["id"], txn, "repeats", "separate")
        self.assertEqual(self._cap()["contributions"], 2 * 1530.0)
        self.assertEqual(self._cap()["questions"], 0)
        self.assertEqual(self._movements()[first["id"]]["txn_id"], txn)

    def test_money_typed_again_after_same_arrives_by_restore(self):
        from oikonome.sync import export, restore
        from .util import make_db
        txn = self._in(dt.date(2026, 10, 14), 1530.0)
        first = self._hand("contribution", 1530.0, dt.date(2026, 10, 12))
        self._answer(first["id"], txn, "covers", "same")
        self._hand("contribution", 1530.0, dt.date(2026, 10, 13))
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, export.build_zip(self.conn))
        cap = equity.capital_summary(dest, self.ent, today=TODAY)
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (1530.0, 1))

    def test_a_transfer_refiled_while_the_answer_waits_is_not_linked(self):
        from unittest import mock
        txn = self._in(dt.date(2026, 11, 3), 1720.0)
        typed = self._hand("contribution", 1720.0, dt.date(2026, 11, 3))
        before = books.entity_transactions(self.conn, self.ent, None)
        # re-filed after the page (and the door's history read) saw it
        self.conn.execute("UPDATE transactions SET category_override ="
                          " 'GENERAL_MERCHANDISE' WHERE id = %s", (txn,))
        with mock.patch.object(books, "entity_transactions",
                               return_value=before):
            with self.assertRaises(equity.PairingChanged):
                self._answer(typed["id"], txn, "covers", "same")
        self.assertIsNone(self._movements()[typed["id"]]["txn_id"])

    def test_the_doors_read_the_history_once_and_never_under_the_lock(self):
        from unittest import mock
        real = books.entity_transactions
        calls = []

        def watched(conn, *a, **kw):
            calls.append(conn.execute(
                "SELECT count(*) AS n FROM pg_locks WHERE locktype ="
                " 'advisory' AND pid = pg_backend_pid()").fetchone()["n"])
            return real(conn, *a, **kw)
        txn = self._in(dt.date(2026, 7, 6), 870.0)
        with mock.patch.object(books, "entity_transactions", watched):
            typed = self._hand("contribution", 870.0, dt.date(2026, 7, 6))
            self.assertEqual(calls, [0])
            calls.clear()
            self._answer(typed["id"], txn, "covers", "separate")
            self.assertEqual(calls, [0])
        self.assertEqual(self._cap()["contributions"], 2 * 870.0)


class AnAnswerFollowsItsLink(_Books):
    """"Same money" is the record of one transfer: when that transfer is
    gone, so is the answer, and the movement is asked about again like any
    record typed by hand."""

    def _confirmed(self, kind, amount, day):
        txn = (self._in if kind == "contribution" else self._out)(day, amount)
        typed = self._hand(kind, amount, day)
        self._answer(typed["id"], txn, "covers", "same")
        m = self._movements()[typed["id"]]
        self.assertEqual((m["txn_id"], m["stands_alone"]), (txn, True))
        return typed["id"], txn

    def test_a_confirmed_record_whose_transfer_is_deleted_is_asked_again(
            self):
        mid, txn = self._confirmed("contribution", 1960.0,
                                   dt.date(2026, 8, 4))
        # the account removed: the transaction is deleted and the foreign
        # key empties the link
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (txn,))
        m = self._movements()[mid]
        self.assertEqual((m["txn_id"], m["stands_alone"]), (None, False))
        # the account re-added: the same transfer under a new id
        back = self._in(dt.date(2026, 8, 4), 1960.0)
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], mid)
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (1960.0, 1))
        self.assertEqual(books.unrecorded_owner_money(
            books.entity_transactions(self.conn, self.ent)), 0.0)
        # the button does not count it a second time
        with self.assertRaises(equity.TransferMayBeRecorded):
            self._press(back)
        self.assertEqual(self._cap()["contributions"], 1960.0)
        self._answer(mid, back, "covers", "same")
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (1960.0, 0))

    def test_a_confirmed_draw_whose_transfer_is_deleted_is_asked_again(self):
        mid, txn = self._confirmed("draw", 845.0, dt.date(2026, 8, 11))
        base.release_fronted_movements(self.conn, [txn], "test")
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (txn,))
        self.assertFalse(self._movements()[mid]["stands_alone"])
        back = self._out(dt.date(2026, 8, 11), 845.0)
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], mid)
        self.assertEqual(self._cap()["draws"], 845.0)

    def test_a_confirmed_contribution_survives_its_account_being_deleted(
            self):
        """Deleting the account goes through the release that removes the
        record of a cost paid personally. The person's own record of a
        transfer is not one: it stays, with what they typed, and is asked
        about again when the transfer comes back."""
        txn = self._in(dt.date(2026, 8, 4), 1730.0)
        typed = self._hand("contribution", 1730.0, dt.date(2026, 8, 4),
                           note="opening deposit")
        self._answer(typed["id"], txn, "covers", "same")
        mid = typed["id"]
        gone = base.purge_account_data(self.conn, self.acct)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM transactions WHERE id = %s",
            (txn,)).fetchone()["n"], 0, gone)
        m = self._movements().get(mid)
        self.assertIsNotNone(m, "the hand record went with the account")
        self.assertEqual((m["txn_id"], m["stands_alone"], m["amount"],
                          m["note"]), (None, False, 1730.0,
                                       "opening deposit"))
        self.assertEqual(self._cap()["contributions"], 1730.0)
        # the account re-added: the transfer is asked about, not counted
        # as unrecorded owner money
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Checking',"
            "'depository','checking',0)", (self.acct,))
        entities.assign_account(self.conn, self.acct, self.ent)
        back = self._in(dt.date(2026, 8, 4), 1730.0)
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], mid)
        self.assertEqual(books.unrecorded_owner_money(
            books.entity_transactions(self.conn, self.ent)), 0.0)

    def test_a_confirmed_contribution_is_kept_when_the_bank_withdraws_the_transfer(  # noqa: E501
            self):
        """A withdrawn transfer's record stops counting and is kept, so a
        late twin brings it back; only the record of a cost paid
        personally is deleted for a withdrawal."""
        mid, txn = self._confirmed("contribution", 620.0,
                                   dt.date(2026, 8, 25))
        stamp = (dt.datetime.now(dt.timezone.utc)
                 - dt.timedelta(days=10)).isoformat()
        self.conn.execute(
            "UPDATE transactions SET removed = 1, removed_at = %s,"
            " raw = jsonb_build_object('feed_removed_at', %s::text)"
            " WHERE id = %s", (stamp, stamp, txn))
        self.assertEqual(equity.release_withdrawn_fronted(
            self.conn, [txn], older_than_days=7), 0)
        m = self._movements().get(mid)
        self.assertIsNotNone(m, "the hand record went with the withdrawal")
        self.assertEqual((m["txn_id"], m["stands_alone"]), (txn, True))

    def test_a_withdrawn_transfers_record_does_not_count_again_when_its_row_is_deleted(  # noqa: E501
            self):
        """A confirmed record on a transfer the bank withdrew is stopped,
        not counted. Deleting that row for good must not hand it back to
        capital as an unlinked, unanswered contribution, and must not
        destroy what the person typed either: the record is kept, and
        stays out of capital."""
        from oikonome.sync import base
        mid, txn = self._confirmed("contribution", 540.0,
                                   dt.date(2026, 8, 26))
        stamp = (dt.datetime.now(dt.timezone.utc)
                 - dt.timedelta(days=10)).isoformat()
        self.conn.execute(
            "UPDATE transactions SET removed = 1, removed_at = %s,"
            " raw = jsonb_build_object('feed_removed_at', %s::text)"
            " WHERE id = %s", (stamp, stamp, txn))
        self.assertEqual(equity.release_withdrawn_fronted(
            self.conn, [txn], older_than_days=7), 0)
        self.assertEqual(
            base.release_fronted_movements(self.conn, [txn], "test"), 0)
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (txn,))
        m = self._movements().get(mid)
        self.assertIsNotNone(m, "the hand record went with the row")
        self.assertEqual((m["txn_id"], m["stands_alone"], m["not_counted"]),
                         (None, False, equity.NOT_COUNTED_STOPPED))
        self.assertEqual(self._cap()["contributions"], 0.0)

    def test_an_install_from_before_the_answer_can_empty_a_link_before_its_migrations_run(  # noqa: E501
            self):
        """The schema file runs on every start, ahead of the numbered
        migrations, and puts the trigger on a table an older install
        already has. It must bring the column the trigger writes with
        it, or every emptied link (a deleted transfer included) is
        refused until the migrations finish."""
        from pathlib import Path
        import psycopg
        from oikonome.db import migrate
        txn = self._in(dt.date(2026, 9, 8), 380.0)
        typed = self._hand("contribution", 380.0, dt.date(2026, 9, 8))
        self.conn.execute(
            "UPDATE equity_movement SET txn_id = %s WHERE id = %s",
            (txn, typed["id"]))
        schema = (Path(migrate.__file__).parent / "schema.sql").read_text()
        try:
            with self.admin.transaction():
                # the table as an older install holds it
                self.admin.execute(
                    "ALTER TABLE equity_movement DROP COLUMN stands_alone")
                self.admin.execute(schema)
                self.admin.execute(
                    "UPDATE equity_movement SET txn_id = NULL WHERE id = %s",
                    (typed["id"],))
                got = self.admin.execute(
                    "SELECT * FROM equity_movement WHERE id = %s",
                    (typed["id"],)).fetchone()
                raise psycopg.Rollback()
        except psycopg.Error as e:
            self.fail(f"the link could not be emptied: {e}")
        self.assertEqual((got["txn_id"], got["stands_alone"]), (None, False))

    def test_a_carried_link_keeps_its_answer(self):
        mid, txn = self._confirmed("contribution", 410.0,
                                   dt.date(2026, 8, 18))
        twin = self._in(dt.date(2026, 8, 18), 410.0)
        self.conn.execute(
            "UPDATE equity_movement SET txn_id = %s WHERE id = %s",
            (twin, mid))
        m = self._movements()[mid]
        self.assertEqual((m["txn_id"], m["stands_alone"]), (twin, True))

    def test_other_money_never_linked_keeps_its_answer(self):
        laptop = self._hand("contribution", 1240.0, dt.date(2026, 5, 6))
        txn = self._in(dt.date(2026, 5, 9), 1240.0)
        self._answer(laptop["id"], txn, "covers", "separate")
        self.conn.execute(
            "UPDATE equity_movement SET note = 'the laptop' WHERE id = %s",
            (laptop["id"],))
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (txn,))
        self.assertTrue(self._movements()[laptop["id"]]["stands_alone"])

    def test_a_restore_without_the_linked_transfer_asks_again(self):
        import io
        import zipfile
        from oikonome.sync import export, restore
        from .util import make_db
        mid, txn = self._confirmed("contribution", 1960.0,
                                   dt.date(2026, 8, 4))
        src = zipfile.ZipFile(io.BytesIO(export.build_zip(self.conn)))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out:
            for name in src.namelist():
                data = src.read(name)
                if name.endswith("transactions.csv"):
                    data = b"\n".join(
                        line for line in data.split(b"\n")
                        if txn.encode() not in line)
                out.writestr(name, data)
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, buf.getvalue())
        got = dest.execute("SELECT txn_id, stands_alone FROM equity_movement"
                           " WHERE id = %s", (mid,)).fetchone()
        self.assertEqual((got["txn_id"], got["stands_alone"]), (None, False))
        back = add_txn(dest, dt.date(2026, 8, 4), -1960.0,
                       "Transfer from Household", account=self.acct,
                       primary="TRANSFER_IN")
        rows = books.entity_transactions(dest, self.ent)
        cover = {t["txn_id"]: t for t in books.owner_transfers(rows)}
        self.assertEqual(cover[back]["owner_covered"]["movement_id"], mid)
        cap = equity.capital_summary(dest, self.ent, today=TODAY)
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (1960.0, 1))


class AStaleTab(_Books):
    """A page answers about the record it showed, and a record the person
    confirmed is never the one removed."""

    def _kept_then_stale(self):
        txn = self._in(dt.date(2026, 9, 8), 1375.0)
        pressed = self._press(txn)
        # typed three days off: the question the stale tab shows
        typed = self._hand("contribution", 1375.0, dt.date(2026, 9, 11))
        shown = typed["pairing"]
        self.assertEqual((shown["state"], shown["recorded_id"]),
                         ("repeats", pressed["id"]))
        # another tab: the pressed record deleted, the same money typed for
        # the transfer's own day and answered "Same"
        equity.delete_movement(self.conn, pressed["id"], self.ent)
        kept = self._hand("contribution", 1375.0, dt.date(2026, 9, 8))
        self.assertEqual(kept["pairing"]["state"], "covers")
        self._answer(kept["id"], txn, "covers", "same")
        return txn, typed, shown, kept

    def test_same_from_a_stale_tab_removes_nothing(self):
        txn, typed, shown, kept = self._kept_then_stale()
        before = self._movements()
        with self.assertRaises(equity.PairingChanged) as e:
            equity.answer_owner_pairing(
                self.conn, self.ent, typed["id"], txn, "repeats", "same",
                recorded_id=shown["recorded_id"])
        self.assertEqual(e.exception.pairing["recorded_id"], kept["id"])
        self.assertEqual(self._movements(), before)

    def test_an_older_client_never_removes_a_confirmed_record(self):
        txn, typed, shown, kept = self._kept_then_stale()
        got = self._answer(typed["id"], txn, "repeats", "same")
        self.assertEqual(got["removed"], typed["id"])
        left = self._movements()
        self.assertEqual(list(left), [kept["id"]])
        self.assertEqual(left[kept["id"]]["txn_id"], txn)
        self.assertEqual(self._cap()["contributions"], 1375.0)

    def test_a_covers_answer_naming_a_record_is_stale(self):
        txn = self._in(dt.date(2026, 9, 15), 690.0)
        typed = self._hand("contribution", 690.0, dt.date(2026, 9, 15))
        with self.assertRaises(equity.PairingChanged):
            equity.answer_owner_pairing(
                self.conn, self.ent, typed["id"], txn, "covers", "same",
                recorded_id=str(uuid.uuid4()))
        self.assertIsNone(self._movements()[typed["id"]]["txn_id"])


if __name__ == "__main__":
    unittest.main()
