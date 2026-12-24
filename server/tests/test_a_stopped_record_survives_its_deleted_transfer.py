"""A record of money the bank took back stays out of capital when the
evidence is deleted, and stays on the list (specs/business-books.md, "A
record whose withdrawn transfer left the ledger").

A contribution, draw or distribution linked to a transfer the bank
withdrew does not count. Deleting that row for good — its account
deleted, an import undone, a wallet unlinked, the row deleted by any
writer — must neither count the record again nor destroy what the person
typed: it is kept, unlinked and stopped, and says so. When a matching
transfer is there the person is asked, and the record counts only once
they answer that it is the same money. The invariant every case here
checks: hard-deleting transactions never changes what capital reads.
"""
import datetime as dt
import io
import uuid
import zipfile
from pathlib import Path

import psycopg

from oikonome.db import migrate, tenancy
from oikonome.engine import books, budget, entities, equity
from oikonome.engine.compat import jsonb
from oikonome.sync import (base, batches, coinbase, export, plan_csv,
                           reanchor, restore)

from .test_a_hand_record_and_its_transfer_are_asked_once import _Books, TODAY
from .util import add_txn, make_db, seed_accounts

D = dt.date
MIGRATION = (Path(migrate.__file__).parent / "migrations"
             / "248_a_stopped_record_is_kept_stopped.sql")
LATEST_LINK_TRIGGER = (
    Path(migrate.__file__).parent / "migrations"
    / "251_a_record_whose_transfer_was_deleted_waits_for_it.sql")
MIGRATION_249 = (Path(migrate.__file__).parent / "migrations"
                 / "249_a_withdrawn_transfers_record_comes_back.sql")


class _Stopped(_Books):

    def _withdraw(self, txn):
        """The bank feed takes a posted row back."""
        self.assertEqual(base.mark_removed(self.conn, [txn]), 1)
        self.conn.execute(
            "UPDATE transactions SET raw = raw || jsonb_build_object("
            "%s::text, now()) WHERE id = %s", (budget.FEED_REMOVED_KEY, txn))

    def _confirmed(self, kind, amount, day, **kw):
        """A record typed by hand and answered "Same money" on its
        transfer: (movement id, transaction id)."""
        txn = (self._in if kind == "contribution" else self._out)(day, amount)
        typed = self._hand(kind, amount, day, **kw)
        self._answer(typed["id"], txn, "covers", "same")
        return typed["id"], txn

    def _stored(self, mid, conn=None):
        return (conn or self.conn).execute(
            "SELECT * FROM equity_movement WHERE id = %s", (mid,)).fetchone()

    def _account_again(self):
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Checking',"
            "'depository','checking',0)", (self.acct,))
        entities.assign_account(self.conn, self.acct, self.ent)

    def _withdrawn_draw_whose_account_is_deleted(self, amount=915.0,
                                                 day=D(2026, 7, 14)):
        self.me = entities.add_member(
            self.conn, self.ent, member_name="Pat", ownership_pct=100,
            is_household=True)["id"]
        mid, txn = self._confirmed("draw", amount, day, member_id=self.me,
                                   note="July rent share")
        self._withdraw(txn)
        base.purge_account_data(self.conn, self.acct)
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM transactions WHERE id = %s", (txn,)).fetchone())
        return mid, txn


class WorkedExamples(_Stopped):

    def test_a_withdrawn_draw_stays_out_after_its_account_is_deleted(self):
        me = entities.add_member(
            self.conn, self.ent, member_name="Pat", ownership_pct=100,
            is_household=True)["id"]
        mid, txn = self._confirmed("draw", 915.0, D(2026, 7, 14),
                                   member_id=me, note="July rent share")
        self.assertEqual(self._cap()["draws"], 915.0)
        self._withdraw(txn)
        self.assertEqual(self._cap()["draws"], 0.0)
        self.assertEqual(self._movements()[mid]["not_counted"],
                         equity.NOT_COUNTED_WITHDRAWN)
        base.purge_account_data(self.conn, self.acct)
        self.assertEqual(self._cap()["draws"], 0.0)
        m = self._movements().get(mid)
        self.assertIsNotNone(m, "the typed draw went with the account")
        self.assertEqual(
            (m["txn_id"], m["amount"], m["note"], m["member_id"],
             m["not_counted"]),
            (None, 915.0, "July rent share", me, equity.NOT_COUNTED_STOPPED))
        self.assertIsNotNone(self._stored(mid)["stopped_at"])
        # and the log says it was kept, never silently
        said = self.conn.execute(
            "SELECT summary FROM activity_log WHERE kind = 'business'"
            " AND action = 'kept_stopped' AND target = %s", (txn,)).fetchone()
        self.assertIsNotNone(said)
        self.assertIn("not counted", said["summary"])

    def test_it_is_asked_about_when_the_transfer_comes_back_and_counts_once_answered(  # noqa: E501
            self):
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()
        self._account_again()
        back = self._out(D(2026, 7, 15), 915.0)
        # asked about, and not counted until the answer
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], mid)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 1))
        self.assertEqual(self._movements()[mid]["not_counted"],
                         equity.NOT_COUNTED_ASKED)
        self._answer(mid, back, "covers", "same")
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (915.0, 0))
        m = self._stored(mid)
        self.assertEqual((m["txn_id"], m["stopped_at"], m["stands_alone"]),
                         (back, None, True))
        self.assertIsNone(self._movements()[mid]["not_counted"])

    def _pressed_on_a_withdrawn_row_beside_an_open_transfer(self):
        """A draw recorded with the button on a transfer the bank then
        withdrew, on one account; on another account of the business an
        open transfer of the same amount two days off, nobody's record.
        Then the first account is deleted: (the record, the open
        transfer)."""
        other = f"b{uuid.uuid4().hex[:6]}"
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,'it1','Ops Savings',"
            "'depository','savings',0)", (other,))
        entities.assign_account(self.conn, other, self.ent)
        gone = self._out(D(2026, 7, 14), 915.0)
        pressed = self._press(gone)
        self._withdraw(gone)
        beside = add_txn(self.conn, D(2026, 7, 16), 915.0,
                         "Transfer to Household", account=other,
                         primary="TRANSFER_OUT")
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 0))
        base.purge_account_data(self.conn, self.acct)
        return pressed["id"], beside

    def test_deleting_an_account_counts_no_stopped_record_through_a_transfer_elsewhere(  # noqa: E501
            self):
        mid, beside = self._pressed_on_a_withdrawn_row_beside_an_open_transfer()
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 1))
        self.assertEqual(self._transfers()[beside]["owner_covered"]
                         ["movement_id"], mid)
        self.assertEqual(self._movements()[mid]["not_counted"],
                         equity.NOT_COUNTED_ASKED)

    def test_same_money_counts_it_once(self):
        mid, beside = self._pressed_on_a_withdrawn_row_beside_an_open_transfer()
        self._answer(mid, beside, "covers", "same")
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (915.0, 0))
        self.assertEqual(self._stored(mid)["txn_id"], beside)

    def test_other_money_counts_the_transfer_once_and_leaves_the_record_stopped(  # noqa: E501
            self):
        mid, beside = self._pressed_on_a_withdrawn_row_beside_an_open_transfer()
        got = self._answer(mid, beside, "covers", "separate")
        self.assertEqual(got["recorded"]["txn_id"], beside)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (915.0, 0))
        m = self._movements()[mid]
        self.assertEqual((m["txn_id"], m["not_counted"]),
                         (None, equity.NOT_COUNTED_STAYS_OUT))
        self.assertIsNotNone(self._stored(mid)["stopped_at"])

    def test_other_money_leaves_the_typed_draw_listed_and_not_counted(self):
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()
        self._account_again()
        back = self._out(D(2026, 7, 15), 915.0)
        got = self._answer(mid, back, "covers", "separate")
        # the transfer is recorded as the button records it: once
        self.assertEqual(got["recorded"]["txn_id"], back)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (915.0, 0))
        m = self._movements()[mid]
        self.assertEqual((m["txn_id"], m["stands_alone"], m["not_counted"]),
                         (None, True, equity.NOT_COUNTED_STAYS_OUT))

    def test_a_button_contribution_on_a_live_transfer_keeps_counting_when_its_account_goes(  # noqa: E501
            self):
        """The money did move: the record of it is the person's own, as a
        draw is, and deleting the account it moved through takes neither
        the record nor the figure."""
        txn = self._in(D(2026, 4, 21), 785.0)
        pressed = self._press(txn)
        self.assertEqual(self._cap()["contributions"], 785.0)
        base.purge_account_data(self.conn, self.acct)
        m = self._movements().get(pressed["id"])
        self.assertIsNotNone(m, "the contribution went with the account")
        self.assertEqual((m["txn_id"], m["not_counted"]), (None, None))
        self.assertIsNone(self._stored(pressed["id"])["stopped_at"])
        self.assertEqual(self._cap()["contributions"], 785.0)

    def test_an_archived_business_is_no_exception(self):
        """Its record sits on a withdrawn transfer in a personal account.
        The release leaves an archived business's records alone, so the
        only thing between the deleted row and a counted record is the
        database's own stop."""
        ent, _ = self._business()
        txn = add_txn(self.conn, D(2026, 5, 19), 345.0,
                      "Transfer to Household", account="chk",
                      primary="TRANSFER_OUT")
        mid = self._hand("distribution", 345.0, D(2026, 5, 19),
                         ent)["id"]
        self.conn.execute(
            "UPDATE equity_movement SET txn_id = %s, stands_alone = true"
            " WHERE id = %s", (txn, mid))
        self._withdraw(txn)
        entities.archive_entity(self.conn, ent)
        self.assertEqual(self._cap(ent)["distributions"], 0.0)
        base.purge_account_data(self.conn, "chk")
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM transactions WHERE id = %s", (txn,)).fetchone())
        self.assertEqual(self._cap(ent)["distributions"], 0.0)
        m = self._stored(mid)
        self.assertIsNotNone(m)
        self.assertEqual((m["txn_id"], m["stopped_at"] is not None),
                         (None, True))


class DeletingRowsNeverMovesCapital(_Stopped):
    """One business holding a record in every state a record can be in,
    then every row of its account deleted, each way rows are deleted."""

    FIGURES = ("contributions", "draws", "distributions", "capital_balance")

    def _on_account(self, acct, item="it1"):
        """Move the fixture business onto an account of a given id."""
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_name)"
            " VALUES (%s, 'manual', 'Test')"
            " ON CONFLICT (tenant_id, id) DO NOTHING", (item,))
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES (%s,%s,'Ops Wallet','depository',"
            "'checking',0)", (acct, item))
        entities.assign_account(self.conn, acct, self.ent)
        self.accts[self.ent] = self.acct = acct

    def _every_state(self):
        # linked to a live transfer, recorded with the button
        self._press(self._out(D(2026, 1, 6), 215.0))
        # linked to a live transfer, typed and confirmed
        self._confirmed("contribution", 465.0, D(2026, 2, 3))
        # linked to a withdrawn transfer, recorded with the button
        t = self._out(D(2026, 3, 3), 335.0)
        self._press(t)
        self._withdraw(t)
        # linked to a withdrawn transfer, typed and confirmed
        _, t = self._confirmed("contribution", 565.0, D(2026, 4, 7))
        self._withdraw(t)
        # typed, with no transfer anywhere near
        self._hand("draw", 185.0, D(2026, 5, 5))
        # typed beside an open transfer: asked, counted once
        self._in(D(2026, 6, 2), 895.0)
        self._hand("contribution", 895.0, D(2026, 6, 3))
        # typed, answered "other money": it and the transfer both count
        other = self._hand("contribution", 745.0, D(2026, 7, 7))
        self._answer(other["id"], self._in(D(2026, 7, 8), 745.0),
                     "covers", "separate")
        # stopped already: its withdrawn transfer was deleted
        _, t = self._confirmed("distribution", 645.0, D(2026, 8, 4))
        self._withdraw(t)
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (t,))
        # and a live open transfer it is taken to be: asked, not counted
        self._out(D(2026, 8, 5), 645.0)
        cap = self._cap()
        self.assertEqual(
            (cap["contributions"], cap["draws"], cap["distributions"],
             cap["questions"]),
            (465.0 + 895.0 + 2 * 745.0, 215.0 + 185.0, 0.0, 2))
        return {k: cap[k] for k in self.FIGURES}

    def _unmoved(self, before):
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM transactions WHERE account_id = %s",
            (self.acct,)).fetchone()["n"], 0, "the rows are still here")
        cap = self._cap()
        self.assertEqual({k: cap[k] for k in self.FIGURES}, before)
        # nothing a person recorded was destroyed
        self.assertEqual(len(self._movements()), 9)

    def test_rows_deleted_by_any_writer(self):
        """The foreign key's own path: no release runs at all."""
        before = self._every_state()
        self.conn.execute("DELETE FROM transactions WHERE account_id = %s",
                          (self.acct,))
        self._unmoved(before)

    def test_an_account_deleted(self):
        before = self._every_state()
        base.purge_account_data(self.conn, self.acct)
        self._unmoved(before)

    def test_an_import_undone(self):
        before = self._every_state()
        self.conn.execute(
            "INSERT INTO import_batches (id, source, account_id, row_count)"
            " VALUES ('batch-s','csv',%s,1)", (self.acct,))
        self.conn.execute(
            "UPDATE transactions SET raw = raw || %s WHERE account_id = %s",
            (jsonb({"_batches": ["batch-s"], "_batch": "batch-s"}),
             self.acct))
        batches.rollback(self.conn, "batch-s")
        self._unmoved(before)

    def test_a_wallet_unlinked(self):
        self._on_account(coinbase.account_id("w1"), coinbase.item_id("w1"))
        before = self._every_state()
        coinbase.rollback(self.conn, "w1")
        self._unmoved(before)

    def test_a_plan_unlinked(self):
        self._on_account(
            plan_csv.account_id(plan_csv.DEFAULT_PROVIDER, "401K"),
            plan_csv.DEFAULT_PROVIDER)
        before = self._every_state()
        plan_csv.rollback(self.conn, "401K")
        self._unmoved(before)


class StoppedRecordsAndPairs(_Stopped):

    def test_a_stopped_record_typed_again_counts_once_with_its_transfer(
            self):
        """The person typed the draw a second time after the first was
        stopped. The record that counts anyway takes the returning
        transfer; the stopped one never takes it from that record, and
        the money counts once throughout."""
        stopped, _ = self._withdrawn_draw_whose_account_is_deleted(
            625.0, D(2026, 9, 8))
        again = self._hand("draw", 625.0, D(2026, 9, 9))
        self.assertEqual(self._cap()["draws"], 625.0)
        self._account_again()
        back = self._out(D(2026, 9, 8), 625.0)
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], again["id"])
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (625.0, 1))
        self.assertEqual(self._movements()[stopped]["not_counted"],
                         equity.NOT_COUNTED_STOPPED)
        self._answer(again["id"], back, "covers", "same")
        self.assertEqual(self._cap()["draws"], 625.0)

    def test_a_stopped_distribution_beside_its_transfer_recorded_as_a_draw_leaves_the_draw_counting_until_answered(  # noqa: E501
            self):
        mid, txn = self._confirmed("distribution", 485.0, D(2026, 10, 6))
        self._withdraw(txn)
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (txn,))
        back = self._out(D(2026, 10, 7), 485.0)
        # recorded with the button by a client that never showed the
        # stopped record's question: the stopped record is held out of
        # the pairing while the button writes, then read again
        self.conn.execute(
            "UPDATE equity_movement SET stands_alone = true WHERE id = %s",
            (mid,))
        pressed = self._press(back)
        self.conn.execute(
            "UPDATE equity_movement SET stands_alone = false WHERE id = %s",
            (mid,))
        self.assertEqual(equity.movement_pairing(
            self.conn, self.ent, mid)["state"], "repeats")
        # the stopped record counts nothing, so the transfer's own
        # record is the one that counts while the question waits
        cap = self._cap()
        self.assertEqual(
            (cap["distributions"], cap["draws"], cap["questions"]),
            (0.0, 485.0, 1))
        self.assertEqual(self._movements()[mid]["not_counted"],
                         equity.NOT_COUNTED_ASKED)
        got = self._answer(mid, back, "repeats", "same")
        self.assertEqual(got["removed"], pressed["id"])
        cap = self._cap()
        self.assertEqual((cap["distributions"], cap["draws"]), (485.0, 0.0))
        self.assertIsNone(self._stored(mid)["stopped_at"])

    def test_records_that_count_pair_before_stopped_ones(self):
        """The four rounds, on the rule itself: a record that counts
        takes an open transfer, then a recorded one; a stopped record
        gets only what is left, open before recorded."""
        day = D(2026, 3, 10)

        def transfer(tid, recorded=None):
            return {"id": tid, "role": "owner_out", "amount": 255.0,
                    "date": day.isoformat(),
                    "owner_recorded": "draw" if recorded else None,
                    "owner_recorded_id": recorded}

        def hand(mid, stopped=False):
            return {"id": mid, "kind": "draw", "amount": 255.0,
                    "date": day, "stopped_at": (
                        dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc)
                        if stopped else None)}
        # the stopped record is read first and is as close in date
        rows = [transfer("open"), transfer("pressed", recorded="r1")]
        books.cover_owner_transfers(
            rows, [hand("stopped", True), hand("counts")])
        self.assertEqual(rows[0]["owner_covered"]["movement_id"], "counts")
        self.assertEqual(rows[1]["owner_repeated"]["movement_id"], "stopped")
        # one recorded transfer only: the record that counts repeats it
        rows = [transfer("pressed", recorded="r1")]
        books.cover_owner_transfers(
            rows, [hand("stopped", True), hand("counts")])
        self.assertEqual(rows[0]["owner_repeated"]["movement_id"], "counts")
        # two stopped records, an open and a recorded transfer
        rows = [transfer("pressed", recorded="r1"), transfer("open")]
        books.cover_owner_transfers(
            rows, [hand("s1", True), hand("s2", True)])
        self.assertEqual(rows[1]["owner_covered"]["movement_id"], "s1")
        self.assertEqual(rows[0]["owner_repeated"]["movement_id"], "s2")

    def test_a_stopped_cost_record_is_not_on_the_review_of_counted_ones(self):
        """The review lists records of a cost paid personally that still
        count though their charge is gone. One stopped with its charge
        counts nothing and is not on it."""
        live = add_txn(self.conn, D(2026, 2, 10), 85.0, "NORTHWIND HOSTING")
        off = add_txn(self.conn, D(2026, 2, 11), 95.0, "NORTHWIND HOSTING")
        kept = equity.contribute_expense(self.conn, self.ent, live)
        gone = equity.contribute_expense(self.conn, self.ent, off)
        self.conn.execute("UPDATE transactions SET removed = 1"
                          " WHERE id = %s", (off,))
        # deleted by a writer that runs no release
        self.conn.execute("DELETE FROM transactions WHERE id = ANY(%s)",
                          ([live, off],))
        self.assertEqual([m["id"] for m in equity.unlinked_fronted(self.conn)],
                         [kept["id"]])
        self.assertEqual(self._movements()[gone["id"]]["not_counted"],
                         equity.NOT_COUNTED_STAYS_OUT)
        self.assertEqual(self._cap()["contributions"], 85.0)
        # nor can the review's delete door reach it by id
        self.assertIsNone(
            equity.delete_unlinked_fronted(self.conn, gone["id"]))
        self.assertIn(gone["id"], self._movements())

    def test_a_cost_record_is_released_whatever_the_sign_of_its_row(self):
        """The record of a cost paid personally says so in its note. On
        a row that now reads as money in it is still that record, not
        the record of an owner transfer, and leaves with the row."""
        txn = self._in(D(2026, 2, 17), 125.0)
        self.conn.execute(
            "INSERT INTO equity_movement (entity_id, kind, amount, date,"
            " txn_id, note) VALUES (%s, 'contribution', 125, '2026-02-17',"
            " %s, %s)", (self.ent, txn, equity.FRONTED_NOTES["contribution"]))
        self.assertEqual(
            base.release_fronted_movements(self.conn, [txn], "test"), 1)
        self.assertEqual(self._movements(), {})

    def test_a_row_a_person_retired_is_not_called_the_banks_doing(self):
        fed = self._out(D(2026, 4, 14), 165.0)
        by_bank = self._press(fed)
        self._withdraw(fed)
        retired = self._out(D(2026, 5, 12), 285.0)
        by_hand = self._press(retired)
        self.conn.execute("UPDATE transactions SET removed = 1"
                          " WHERE id = %s", (retired,))
        got = self._movements()
        self.assertEqual(got[by_bank["id"]]["not_counted"],
                         equity.NOT_COUNTED_WITHDRAWN)
        self.assertEqual(got[by_hand["id"]]["not_counted"],
                         equity.NOT_COUNTED_GONE)
        self.assertNotIn("bank", equity.NOT_COUNTED_GONE)
        # once the rows are gone nothing says why they left
        self.conn.execute("DELETE FROM transactions WHERE id = ANY(%s)",
                          ([fed, retired],))
        got = self._movements()
        self.assertEqual({got[by_bank["id"]]["not_counted"],
                          got[by_hand["id"]]["not_counted"]},
                         {equity.NOT_COUNTED_STOPPED})
        self.assertNotIn("bank", equity.NOT_COUNTED_STOPPED)
        said = self.conn.execute(
            "SELECT summary FROM activity_log WHERE kind = 'business'"
            " AND action = 'kept_stopped'").fetchall()
        self.assertFalse([s for s in said if "bank" in s["summary"]])

    def test_a_pair_nobody_answered_counts_once_after_its_account_is_deleted(
            self):
        """A transfer recorded with the button and typed again by hand
        counts once while the question waits. Deleting the account must
        not answer it by counting both: the button's record, the one
        already left out, stays out, and the question comes back with
        the transfer."""
        t_in = self._in(D(2026, 4, 21), 785.0)
        self._press(t_in)
        self._hand("contribution", 785.0, D(2026, 4, 22))
        t_out = self._out(D(2026, 5, 19), 325.0)
        self._press(t_out)
        self._hand("draw", 325.0, D(2026, 5, 20))
        before = self._cap()
        self.assertEqual(
            (before["contributions"], before["draws"], before["questions"]),
            (785.0, 325.0, 2))
        base.purge_account_data(self.conn, self.acct)
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["draws"]),
                         (785.0, 325.0))
        self.assertEqual(len(self._movements()), 4)
        self._account_again()
        self._in(D(2026, 4, 21), 785.0)
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["draws"],
                          cap["questions"]), (785.0, 325.0, 1))

    def test_a_transfers_record_keeps_counting_when_the_hand_record_beside_it_is_stopped(  # noqa: E501
            self):
        """A stopped hand record counts only through its pair with the
        transfer the button recorded. Deleting the account ends the pair;
        the button's record is then the one record of money that moved,
        and must not be stopped with it."""
        hand, old = self._confirmed("draw", 785.0, D(2026, 10, 6))
        self._withdraw(old)
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (old,))
        live = self._out(D(2026, 10, 7), 785.0)
        # the button pressed by a client that showed no question
        self.conn.execute(
            "UPDATE equity_movement SET stands_alone = true WHERE id = %s",
            (hand,))
        pressed = self._press(live)
        self.conn.execute(
            "UPDATE equity_movement SET stands_alone = false WHERE id = %s",
            (hand,))
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (785.0, 1))
        base.purge_account_data(self.conn, self.acct)
        self.assertEqual(self._cap()["draws"], 785.0)
        self.assertIsNone(self._stored(pressed["id"])["stopped_at"])
        self.assertIsNotNone(self._stored(hand)["stopped_at"])
        # the transfer back: the record that counts is asked about, the
        # stopped one gets nothing
        self._account_again()
        back = self._out(D(2026, 10, 7), 785.0)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (785.0, 1))
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], pressed["id"])

    def test_a_stopped_record_stays_stopped_when_the_transfer_it_is_asked_about_is_deleted(  # noqa: E501
            self):
        """A stopped record beside a live transfer is a question, never
        a figure: deleting that transfer's account has nothing to keep
        counting, and the question comes back with the transfer."""
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()
        self._account_again()
        self._out(D(2026, 7, 15), 915.0)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 1))
        base.purge_account_data(self.conn, self.acct)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 0))
        m = self._movements()[mid]
        self.assertEqual((m["txn_id"], m["not_counted"]),
                         (None, equity.NOT_COUNTED_STOPPED))
        self.assertIsNotNone(self._stored(mid)["stopped_at"])
        self._account_again()
        self._out(D(2026, 7, 15), 915.0)
        cap = self._cap()
        self.assertEqual((cap["draws"], cap["questions"]), (0.0, 1))

    def _left_out_half_beside_a_second_transfer(self, kind, move):
        """A transfer recorded with the button and typed again by hand,
        and a second open transfer of the same amount the hand record
        cannot reach but the button's record can."""
        first = move(D(2026, 3, 1), 1150.0)
        pressed = self._press(first)
        self._hand(kind, 1150.0, D(2026, 2, 26))
        second = move(D(2026, 3, 4), 1150.0)
        return pressed["id"], [first, second]

    def _counts_once_with_the_left_out_half_stopped(self, kind, figure,
                                                    move, delete):
        pressed, rows = self._left_out_half_beside_a_second_transfer(
            kind, move)
        cap = self._cap()
        self.assertEqual((cap[figure], cap["questions"]), (1150.0, 1))
        delete(rows)
        self.assertEqual(self._cap()[figure], 1150.0)
        self.assertIsNotNone(self._stored(pressed)["stopped_at"])

    def test_the_half_stopped_as_its_account_goes_is_not_started_again_by_a_second_transfer_going_with_it(  # noqa: E501
            self):
        self._counts_once_with_the_left_out_half_stopped(
            "contribution", "contributions", self._in,
            lambda rows: base.purge_account_data(self.conn, self.acct))

    def test_the_same_for_a_draw(self):
        self._counts_once_with_the_left_out_half_stopped(
            "draw", "draws", self._out,
            lambda rows: base.purge_account_data(self.conn, self.acct))

    def test_the_same_when_an_import_is_undone(self):
        """The undone import and the unlinks hand the release their rows
        the same way."""
        def delete(rows):
            self.conn.execute(
                "INSERT INTO import_batches (id, source, account_id,"
                " row_count) VALUES ('batch-p','csv',%s,2)", (self.acct,))
            self.conn.execute(
                "UPDATE transactions SET raw = raw || %s"
                " WHERE id = ANY(%s)",
                (jsonb({"_batches": ["batch-p"], "_batch": "batch-p"}),
                 rows))
            batches.rollback(self.conn, "batch-p")
            self.assertIsNone(self.conn.execute(
                "SELECT 1 FROM transactions WHERE id = ANY(%s)",
                (rows,)).fetchone())
        self._counts_once_with_the_left_out_half_stopped(
            "contribution", "contributions", self._in, delete)

    def test_the_release_stamps_no_record_of_a_closed_business(self):
        """An archived business's records only ever lose their link:
        the release, whatever rows it is handed, stops neither half of
        a waiting pair there and starts no stopped record again."""
        ent, _ = self._business()
        t_in = self._in(D(2026, 4, 21), 785.0, ent)
        pressed = self._press(t_in, ent)
        typed = self._hand("contribution", 785.0, D(2026, 4, 22), ent)
        old = self._out(D(2026, 9, 1), 255.0, ent)
        gone = self._hand("draw", 255.0, D(2026, 9, 1), ent)["id"]
        self._answer(gone, old, "covers", "same", ent)
        self._withdraw(old)
        self.conn.execute("DELETE FROM transactions WHERE id = %s", (old,))
        t_out = self._out(D(2026, 9, 2), 255.0, ent)
        entities.archive_entity(self.conn, ent)
        with self.conn.transaction():
            base.release_fronted_movements(self.conn, [t_in, t_out],
                                           "a deleted account")
        self.assertEqual(
            [(self._stored(i)["txn_id"],
              self._stored(i)["stopped_at"] is not None)
             for i in (pressed["id"], typed["id"], gone)],
            [(t_in, False), (None, False), (None, True)])

    def test_a_hand_record_repeating_a_confirmed_one_stays_out_after_the_account_is_deleted(  # noqa: E501
            self):
        """Beside a confirmed record the newer hand record is the one
        left out. With the row gone the confirmed record goes on
        counting and the newer one stays out."""
        first, _ = self._confirmed("contribution", 535.0, D(2026, 11, 3))
        again = self._hand("contribution", 535.0, D(2026, 11, 4))
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (535.0, 1))
        base.purge_account_data(self.conn, self.acct)
        self.assertEqual(self._cap()["contributions"], 535.0)
        self.assertIsNone(self._stored(first)["stopped_at"])
        self.assertIsNotNone(self._stored(again["id"])["stopped_at"])
        self._account_again()
        self._in(D(2026, 11, 3), 535.0)
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (535.0, 1))

    def test_a_cost_record_on_a_retired_row_promises_no_transfer(self):
        charge = add_txn(self.conn, D(2026, 2, 12), 75.0,
                         "NORTHWIND HOSTING")
        cost = equity.contribute_expense(self.conn, self.ent, charge)
        self.conn.execute("UPDATE transactions SET removed = 1"
                          " WHERE id = %s", (charge,))
        self.assertEqual(self._movements()[cost["id"]]["not_counted"],
                         equity.NOT_COUNTED_STAYS_OUT)

    def test_a_button_contribution_on_a_withdrawn_transfer_is_kept_for_its_twin(  # noqa: E501
            self):
        """The nightly release of a withdrawn charge's cost record leaves
        the record of an owner transfer: it is stopped while the row is
        off the ledger, and a late twin brings it back."""
        txn = self._in(D(2026, 8, 25), 505.0)
        pressed = self._press(txn)
        stamp = (dt.datetime.now(dt.timezone.utc)
                 - dt.timedelta(days=10)).isoformat()
        self.conn.execute(
            "UPDATE transactions SET removed = 1, removed_at = %s,"
            " raw = jsonb_build_object('feed_removed_at', %s::text)"
            " WHERE id = %s", (stamp, stamp, txn))
        self.assertEqual(equity.release_withdrawn_fronted(
            self.conn, [txn], older_than_days=7), 0)
        m = self._movements().get(pressed["id"])
        self.assertIsNotNone(m, "the record went with the withdrawal")
        self.assertEqual((m["txn_id"], m["not_counted"]),
                         (txn, equity.NOT_COUNTED_WITHDRAWN))
        self.assertEqual(self._cap()["contributions"], 0.0)


class TheStopIsTheDatabases(_Stopped):

    def test_another_households_record_on_the_same_transaction_id_is_untouched(  # noqa: E501
            self):
        """A transaction id is unique only inside a household, and a
        cascade from a deleted account runs as the table's owner, where
        row security narrows nothing: the stop must name the household."""
        shared = f"same-{uuid.uuid4().hex[:8]}"
        ours = add_txn(self.conn, D(2026, 6, 16), 735.0,
                       "Transfer to Household", account=self.acct,
                       primary="TRANSFER_OUT", txn_id=shared)
        mine = self._press(ours)
        self._withdraw(ours)

        tid2 = str(tenancy.create_tenant(
            self.admin, f"pair-{uuid.uuid4().hex[:8]}"))
        theirs = tenancy.tenant_connect(tid2)
        self.addCleanup(theirs.close)
        seed_accounts(theirs)
        theirs.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('ops','it1','Ops Checking',"
            "'depository','checking',0)")
        ent2 = entities.create_entity(
            theirs, name="Example Supply", structure="single_member_llc",
            business_start_date="2025-01-01")["id"]
        entities.assign_account(theirs, "ops", ent2)
        add_txn(theirs, D(2026, 6, 16), 735.0, "Transfer to Household",
                account="ops", primary="TRANSFER_OUT", txn_id=shared)
        other = equity.record_owner_transfer(theirs, ent2, shared)

        # the account deleted outright, as the owner of the tables
        self.admin.execute(
            "DELETE FROM accounts WHERE tenant_id = %s AND id = %s",
            (self.tid, self.acct))
        m = self._stored(mine["id"])
        self.assertEqual((m["txn_id"], m["stopped_at"] is not None),
                         (None, True))
        o = self._stored(other["id"], theirs)
        self.assertEqual((o["txn_id"], o["stopped_at"]), (shared, None))
        self.assertEqual(equity.capital_summary(
            theirs, ent2, today=TODAY)["draws"], 735.0)

    def test_a_stopped_record_cannot_be_linked_and_stopped(self):
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()
        self._account_again()
        back = self._out(D(2026, 7, 15), 915.0)
        # any writer making the link clears the stop
        self.conn.execute(
            "UPDATE equity_movement SET txn_id = %s WHERE id = %s",
            (back, mid))
        self.assertIsNone(self._stored(mid)["stopped_at"])
        # and none can write the two together
        other = self._out(D(2026, 1, 21), 65.0)
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.admin.execute(
                "INSERT INTO equity_movement (tenant_id, entity_id, kind,"
                " amount, date, txn_id, stopped_at) VALUES (%s,%s,'draw',"
                " 65, '2026-01-21', %s, now())",
                (self.tid, self.ent, other))

    def test_an_install_from_before_the_stop_can_delete_and_link_before_its_migrations_run(  # noqa: E501
            self):
        """The schema file runs on every start, ahead of the numbered
        migrations, and puts both triggers on tables an older install
        already has. It must bring the column they write with it, or
        every re-made link and every delete of a row off the ledger is
        refused until the migrations finish."""
        txn = self._out(D(2026, 9, 22), 395.0)
        pressed = self._press(txn)
        self._withdraw(txn)
        typed = self._hand("draw", 45.0, D(2026, 1, 13))
        live = self._out(D(2026, 11, 3), 45.0)
        schema = (Path(migrate.__file__).parent / "schema.sql").read_text()
        try:
            with self.admin.transaction():
                # the table as an older install holds it
                self.admin.execute("ALTER TABLE equity_movement"
                                   " DROP COLUMN stopped_at CASCADE")
                self.admin.execute(schema)
                self.admin.execute(
                    "UPDATE equity_movement SET txn_id = %s WHERE id = %s",
                    (live, typed["id"]))
                self.admin.execute(
                    "DELETE FROM transactions WHERE tenant_id = %s"
                    " AND id = %s", (self.tid, txn))
                got = self.admin.execute(
                    "SELECT * FROM equity_movement WHERE id = %s",
                    (pressed["id"],)).fetchone()
                raise psycopg.Rollback()
        except psycopg.Error as e:
            self.fail(f"the schema file left a write refused: {e}")
        self.assertEqual((got["txn_id"], got["stopped_at"] is not None),
                         (None, True))

    def test_deleting_a_business_forever_waits_for_the_pairing_lock(self):
        """A row deleted while off the ledger locks its records under
        the household's pairing lock; a delete-forever takes the same
        records from the business's side, so it takes that lock first."""
        name = self.conn.execute(
            "SELECT name FROM business_entity WHERE id = %s",
            (self.ent,)).fetchone()["name"]
        holder = tenancy.tenant_connect(self.tid)
        self.addCleanup(holder.close)
        self.conn.execute("SET lock_timeout = '300ms'")
        try:
            with holder.transaction():
                reanchor.hold_pairing_lock(holder)
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    entities.delete_forever(self.conn, self.ent, name)
        finally:
            self.conn.execute("RESET lock_timeout")
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM business_entity WHERE id = %s",
            (self.ent,)).fetchone())
        self.assertIsNotNone(
            entities.delete_forever(self.conn, self.ent, name))


class TheStopInsideLargerDeletes(_Stopped):
    """The stop runs as a row trigger inside deletes that also take the
    records themselves. Neither may be refused."""

    _every_state = DeletingRowsNeverMovesCapital._every_state
    FIGURES = DeletingRowsNeverMovesCapital.FIGURES

    def test_a_household_erased_with_records_in_every_state(self):
        self._every_state()
        tenancy.delete_tenant_rows(self.admin, self.tid)
        for table in ("equity_movement", "transactions", "business_entity"):
            self.assertEqual(self.admin.execute(
                f"SELECT count(*) AS n FROM {table} WHERE tenant_id = %s",
                (self.tid,)).fetchone()["n"], 0, table)

    def test_a_business_deleted_forever_with_records_in_every_state(self):
        self._every_state()
        name = self.conn.execute(
            "SELECT name FROM business_entity WHERE id = %s",
            (self.ent,)).fetchone()["name"]
        self.assertIsNotNone(
            entities.delete_forever(self.conn, self.ent, name))
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM equity_movement").fetchone()["n"], 0)
        # its rows stay on the ledger and can still be deleted after
        base.purge_account_data(self.conn, self.acct)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM transactions WHERE account_id = %s",
            (self.acct,)).fetchone()["n"], 0)


class RecordsDeletedWithTheirRowComeBackStopped(_Stopped):
    """The migration's own backfill, run again over log lines planted
    here (it is written to be run twice)."""

    def _logged(self, kind, amount, day, *, note=None, answered=False,
                actor="a deleted account", conn=None, ent=None,
                txn="a-deleted-row", member=None):
        mid = str(uuid.uuid4())
        (conn or self.conn).execute(
            "INSERT INTO activity_log (actor, kind, action, target, label,"
            " summary, detail) VALUES (%s, 'business', 'released',"
            " %s, 'a record', 'a record', %s)",
            (actor, txn, jsonb({"movement": {
                "id": mid, "entity_id": ent or self.ent, "kind": kind,
                "amount": amount, "date": day.isoformat(),
                "member_id": member, "txn_id": txn, "form": None,
                "note": note, "stands_alone": answered}})))
        return mid

    def _backfill(self):
        self.admin.execute(MIGRATION.read_text())
        # the file also defines the link trigger as it stood then; a later
        # migration replaced it, and the database is shared with every
        # module after this one, so the current definition goes back
        self.admin.execute(LATEST_LINK_TRIGGER.read_text())

    def test_the_backfill_brings_back_what_was_deleted_and_moves_no_figure(
            self):
        draw = self._logged("draw", 705.0, D(2026, 3, 17),
                            note="March draw")
        confirmed = self._logged("contribution", 975.0, D(2026, 3, 2),
                                 note="seed money", answered=True,
                                 actor="an undone import")
        pressed = self._logged("contribution", 345.0, D(2026, 3, 24),
                               note="owner transfer into the business",
                               actor="an unlinked wallet")
        # typed again by the person since: not brought back beside it
        retyped = self._logged("distribution", 455.0, D(2026, 4, 14))
        self._hand("distribution", 455.0, D(2026, 4, 17))
        # the record of a cost paid personally left with its cost
        cost = self._logged("contribution", 88.0, D(2026, 4, 21),
                            note=equity.FRONTED_NOTES["contribution"])
        # a line some other writer logged, and one that holds no record
        feed = self._logged("draw", 99.0, D(2026, 4, 28),
                            actor="the bank feed")
        self.conn.execute(
            "INSERT INTO activity_log (actor, kind, action, label, summary,"
            " detail) VALUES ('a deleted account', 'business', 'released',"
            " 'x', 'x', %s)",
            (jsonb({"movement": {"id": "no-id", "entity_id": self.ent,
                                 "kind": "draw", "amount": "a lot",
                                 "date": "someday"}}),))
        # another household's line naming this household's business
        tid2 = str(tenancy.create_tenant(
            self.admin, f"pair-{uuid.uuid4().hex[:8]}"))
        theirs = tenancy.tenant_connect(tid2)
        self.addCleanup(theirs.close)
        foreign = self._logged("draw", 61.0, D(2026, 5, 5), conn=theirs)

        before = self._cap()
        self._backfill()
        self.assertEqual(self._cap(), before)
        got = self._movements()
        for mid, kind, amount, note in (
                (draw, "draw", 705.0, "March draw"),
                (confirmed, "contribution", 975.0, "seed money"),
                (pressed, "contribution", 345.0,
                 "owner transfer into the business")):
            m = got.get(mid)
            self.assertIsNotNone(m, kind)
            self.assertEqual(
                (m["kind"], m["amount"], m["note"], m["txn_id"],
                 m["stands_alone"], m["not_counted"]),
                (kind, amount, note, None, False, equity.NOT_COUNTED_STOPPED))
            self.assertIsNotNone(self._stored(mid)["stopped_at"])
        for mid in (retyped, cost, feed):
            self.assertNotIn(mid, got)
        self.assertIsNone(self.admin.execute(
            "SELECT 1 FROM equity_movement WHERE id = %s",
            (foreign,)).fetchone())
        # a second run brings back nothing more
        self._backfill()
        self.assertEqual(len(self._movements()), len(got))
        self.assertEqual(self._cap(), before)
        # brought back able to pair: its transfer returning is asked
        # about, and counts once answered
        back = self._out(D(2026, 3, 18), 705.0)
        self.assertEqual(self._transfers()[back]["owner_covered"]
                         ["movement_id"], draw)
        self.assertEqual(self._cap()["draws"], before["draws"])
        self._answer(draw, back, "covers", "same")
        self.assertEqual(self._cap()["draws"], before["draws"] + 705.0)


class ATransfersRecordTheWithdrawalDeletedComesBack(
        RecordsDeletedWithTheirRowComeBackStopped):
    """The later backfill: the button's record of a transfer in, deleted
    once the bank had withdrawn the transfer. Run over log lines planted
    here, twice."""

    BUTTON = "owner transfer into the business"
    test_the_backfill_brings_back_what_was_deleted_and_moves_no_figure = None

    def _backfill(self):
        self.admin.execute(MIGRATION_249.read_text())

    def _feed(self, amount, day, **kw):
        kw.setdefault("note", self.BUTTON)
        return self._logged("contribution", amount, day,
                            actor="the bank feed", **kw)

    def test_it_comes_back_where_the_rule_puts_it_and_moves_no_figure(self):
        me = entities.add_member(
            self.conn, self.ent, member_name="Pat", ownership_pct=100,
            is_household=True)["id"]
        # the withdrawn transfer is still here: linked to it, not counted
        held = self._in(D(2026, 2, 10), 2150.0)
        self._withdraw(held)
        linked = self._feed(2150.0, D(2026, 2, 10), txn=held, member=me)
        # the row is gone: unlinked and stopped, and a member who has
        # left the business is not named
        gone = self._feed(1350.0, D(2026, 3, 10),
                          member=str(uuid.uuid4()))
        # not brought back: a line for a row that is gone and that does
        # not say it recorded a transfer
        unsaid = self._feed(640.0, D(2026, 3, 17), note="spring")
        # the record of a cost paid personally, whatever row it sat on
        row = self._in(D(2026, 3, 24), 88.0)
        self._withdraw(row)
        cost = self._feed(88.0, D(2026, 3, 24), txn=row,
                          note=equity.FRONTED_NOTES["contribution"])
        # a record on money out was a cost's
        charge = self._out(D(2026, 4, 7), 72.0)
        self._withdraw(charge)
        on_a_charge = self._feed(72.0, D(2026, 4, 7), txn=charge,
                                 note="desk")
        # recorded again by the person since
        again = self._feed(455.0, D(2026, 4, 14))
        self._hand("contribution", 455.0, D(2026, 4, 17))
        # the row already carries a record
        taken = self._in(D(2026, 5, 5), 935.0)
        self._press(taken)
        self._withdraw(taken)
        beside = self._feed(935.0, D(2026, 5, 20), txn=taken)
        # another kind, and another household's line naming this business
        draw = self._logged("draw", 99.0, D(2026, 5, 26),
                            actor="the bank feed")
        tid2 = str(tenancy.create_tenant(
            self.admin, f"pair-{uuid.uuid4().hex[:8]}"))
        theirs = tenancy.tenant_connect(tid2)
        self.addCleanup(theirs.close)
        foreign = self._feed(61.0, D(2026, 6, 2), conn=theirs, txn=held)

        before = self._cap()
        self._backfill()
        landed = self._cap()
        # the record written back onto the withdrawn row is named beside
        # capital, as one waiting on a transfer the bank withdrew
        after = dict(landed)
        self.assertEqual(after.pop("withdrawn"), before.pop("withdrawn") + 1)
        after.pop("withdrawn_note")
        before.pop("withdrawn_note")
        self.assertEqual(after, before)
        before = landed
        got = self._movements()
        m = got.get(linked)
        self.assertIsNotNone(m)
        self.assertEqual(
            (m["kind"], m["amount"], m["txn_id"], m["member_id"],
             m["stands_alone"], m["not_counted"]),
            ("contribution", 2150.0, held, me, False,
             equity.NOT_COUNTED_WITHDRAWN))
        self.assertIsNone(self._stored(linked)["stopped_at"])
        m = got.get(gone)
        self.assertIsNotNone(m)
        self.assertEqual(
            (m["amount"], m["txn_id"], m["member_id"], m["not_counted"]),
            (1350.0, None, None, equity.NOT_COUNTED_STOPPED))
        self.assertIsNotNone(self._stored(gone)["stopped_at"])
        for mid in (unsaid, cost, on_a_charge, again, beside, draw):
            self.assertNotIn(mid, got)
        self.assertIsNone(self.admin.execute(
            "SELECT 1 FROM equity_movement WHERE id = %s",
            (foreign,)).fetchone())
        # a second run brings back nothing more
        self._backfill()
        self.assertEqual(len(self._movements()), len(got))
        self.assertEqual(self._cap(), before)
        # the withdrawn transfer's twin carries the record, and it counts
        twin = self._in(D(2026, 2, 10), 2150.0)
        self.assertIsNotNone(reanchor.carry(self.conn, held, twin))
        self.assertEqual(self._stored(linked)["txn_id"], twin)
        self.assertEqual(self._cap()["contributions"],
                         before["contributions"] + 2150.0)

    def test_two_lines_for_the_same_money_bring_back_one_record(self):
        first = self._feed(1450.0, D(2026, 9, 8))
        later = self._feed(1450.0, D(2026, 9, 10))
        apart = self._feed(1450.0, D(2026, 9, 29))
        self._backfill()
        got = self._movements()
        self.assertEqual(
            sorted(m["date"] for m in got.values()),
            ["2026-09-10", "2026-09-29"])
        self.assertNotIn(first, got)
        self.assertIn(later, got)
        self.assertIn(apart, got)
        self._backfill()
        self.assertEqual(len(self._movements()), 2)

    def test_a_closed_business_gets_no_record_back(self):
        ent, _ = self._business()
        mid = self._feed(1650.0, D(2026, 10, 6), ent=ent)
        entities.archive_entity(self.conn, ent)
        self._backfill()
        self.assertIsNone(self._stored(mid))

    def test_a_transfer_back_on_the_ledger_is_asked_about_not_linked(self):
        """The row the record named is live again: nothing is linked on
        the log's word. The record comes back stopped, the open
        transfer beside it is a question, and no figure moves until it
        is answered."""
        live = self._in(D(2026, 8, 11), 1250.0)
        mid = self._feed(1250.0, D(2026, 8, 11), txn=live)
        self._backfill()
        m = self._stored(mid)
        self.assertEqual((m["txn_id"], m["stopped_at"] is not None),
                         (None, True))
        self.assertEqual(self._transfers()[live]["owner_covered"]
                         ["movement_id"], mid)
        cap = self._cap()
        self.assertEqual((cap["contributions"], cap["questions"]),
                         (0.0, 1))


class ARestoreCarriesTheStop(_Stopped):

    def _restored(self, archive):
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, archive)
        return dest

    def _rewritten(self, archive, member, change):
        src = zipfile.ZipFile(io.BytesIO(archive))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out:
            for name in src.namelist():
                data = src.read(name)
                if name.endswith(member):
                    data = change(data)
                out.writestr(name, data)
        return buf.getvalue()

    def test_a_stopped_record_lands_stopped(self):
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()
        dest = self._restored(export.build_zip(self.conn))
        m = self._stored(mid, dest)
        self.assertEqual((m["txn_id"], m["stopped_at"] is not None),
                         (None, True))
        self.assertEqual(equity.capital_summary(
            dest, self.ent, today=TODAY)["draws"], 0.0)

    def test_an_archive_from_before_the_column_lands_as_it_read_there(self):
        """An older build wrote no such column and counted every unlinked
        record; its archive lands them as it read them."""
        mid, _ = self._withdrawn_draw_whose_account_is_deleted()

        def without_the_column(data):
            import csv
            rows = list(csv.reader(io.StringIO(data.decode())))
            at = rows[0].index("stopped_at")
            out = io.StringIO()
            csv.writer(out).writerows(
                [c for n, c in enumerate(r) if n != at] for r in rows)
            return out.getvalue().encode()
        dest = self._restored(self._rewritten(
            export.build_zip(self.conn), "equity_movement.csv",
            without_the_column))
        self.assertIsNone(self._stored(mid, dest)["stopped_at"])
        self.assertEqual(equity.capital_summary(
            dest, self.ent, today=TODAY)["draws"], 915.0)

    def test_a_link_that_lands_is_never_stopped(self):
        mid, txn = self._confirmed("draw", 275.0, D(2026, 6, 9))
        self._withdraw(txn)
        dest = self._restored(export.build_zip(self.conn))
        m = self._stored(mid, dest)
        self.assertEqual((m["txn_id"], m["stopped_at"]), (txn, None))
        # the linked row says it: withdrawn there, not counted here
        self.assertEqual(equity.capital_summary(
            dest, self.ent, today=TODAY)["draws"], 0.0)

    def test_a_link_lost_to_a_row_the_archive_held_as_withdrawn_lands_stopped(  # noqa: E501
            self):
        """The archive carries the withdrawn row but it does not land
        (its account is not in the archive): the record lands unlinked,
        and must not start counting money the archive itself said never
        moved."""
        mid, txn = self._confirmed("draw", 275.0, D(2026, 6, 9))
        live_mid, live_txn = self._confirmed("draw", 195.0, D(2026, 6, 23))
        self._withdraw(txn)
        acct = self.acct.encode()

        def without_the_account(data):
            return b"\n".join(line for line in data.split(b"\n")
                              if not line.startswith(acct + b","))
        dest = self._restored(self._rewritten(
            export.build_zip(self.conn), "accounts.csv",
            without_the_account))
        self.assertIsNone(dest.execute(
            "SELECT 1 FROM transactions WHERE id = ANY(%s)",
            ([txn, live_txn],)).fetchone(), "the rows landed after all")
        m = self._stored(mid, dest)
        self.assertEqual((m["txn_id"], m["stopped_at"] is not None),
                         (None, True))
        # a record whose lost row was live keeps counting
        self.assertIsNone(self._stored(live_mid, dest)["stopped_at"])
        self.assertEqual(equity.capital_summary(
            dest, self.ent, today=TODAY)["draws"], 195.0)

    def test_a_lost_link_to_a_row_the_archive_spells_as_not_removed_keeps_counting(  # noqa: E501
            self):
        """An archive may spell a live row's `removed` as a boolean. A
        record whose link is lost to such a row was counted there, and
        lands counting."""
        mid, txn = self._confirmed("draw", 365.0, D(2026, 6, 16))
        acct = self.acct.encode()

        def without_the_account(data):
            return b"\n".join(line for line in data.split(b"\n")
                              if not line.startswith(acct + b","))

        def spelled_false(data):
            import csv
            rows = list(csv.reader(io.StringIO(data.decode())))
            at = rows[0].index("removed")
            for r in rows[1:]:
                if r[0] == txn:
                    r[at] = "false"
            out = io.StringIO()
            csv.writer(out).writerows(rows)
            return out.getvalue().encode()
        dest = self._restored(self._rewritten(self._rewritten(
            export.build_zip(self.conn), "accounts.csv",
            without_the_account), "transactions.csv", spelled_false))
        self.assertIsNone(dest.execute(
            "SELECT 1 FROM transactions WHERE id = %s", (txn,)).fetchone())
        m = self._stored(mid, dest)
        self.assertEqual((m["txn_id"], m["stopped_at"]), (None, None))
        self.assertEqual(equity.capital_summary(
            dest, self.ent, today=TODAY)["draws"], 365.0)
