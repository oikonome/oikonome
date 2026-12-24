"""A restore into a household that kept working after the backup never lands
the backup's child rows beside, or over, the newer ones under a parent the
household already holds (specs/restore-landers.md, "A parent already here").

What is here now wins; the archive only adds what cannot contradict it; what
is left out is counted `present` and told. And the other half, which is why
most people restore: a child lost since the backup, with nothing in its
place, comes back.

Synthetic names and numbers throughout.
"""

import csv
import datetime as dt
import io
import unittest
import zipfile

from oikonome.engine import entities, links, reporting
from oikonome.engine.compat import jsonb
from oikonome.sync import adopt, base, export, reanchor, restore
from oikonome.web import data

from .util import _ensure_db, add_txn, make_db, write_config

DAY = dt.date(2031, 3, 4)
SOON = dt.date(2031, 3, 6)


def _without(data_, member, column):
    """The archive as a build from before `column` wrote it."""
    src, out = zipfile.ZipFile(io.BytesIO(data_)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in src.namelist():
            body = src.read(name)
            if name == member:
                rows = list(csv.reader(io.StringIO(body.decode())))
                at = rows[0].index(column)
                text = io.StringIO()
                csv.writer(text).writerows(
                    r[:at] + r[at + 1:] for r in rows)
                body = text.getvalue().encode()
            z.writestr(name, body)
    return out.getvalue()


class _Household(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def backup(self):
        return export.build_zip(self.conn)

    def restore(self, z):
        result, out = restore.restore_outcomes(self.conn, z)
        self.told = " ".join(result.get("_notes") or [])
        return out

    def rows(self, sql, *args):
        return [tuple(r.values()) for r in self.conn.execute(sql, args)]

    def assert_left_out(self, out, table, n):
        self.assertEqual(out.written.get(table, 0), 0, table)
        self.assertEqual(out.refused.get((table, "present")), n, table)
        self.assertIn("left out of the backup", self.told)

    def assert_came_back(self, out, table, n):
        self.assertEqual(out.written.get(table), n, table)
        self.assertIn("already here", self.told)
        self.assertIn("If you had removed any of them on purpose", self.told)


class Reimbursements(_Household):

    def setUp(self):
        super().setUp()
        add_txn(self.conn, DAY, 73.0, "INVENTED SUPPER", txn_id="supper")
        for i in ("first", "second"):
            add_txn(self.conn, DAY, -73.0, f"INVENTED {i} DEPOSIT", txn_id=i,
                    account="chk", primary="INCOME")

    def pairs(self):
        return self.rows("SELECT expense_id, reimburse_id, partial"
                         " FROM reimbursements ORDER BY 1, 2")

    def ledger(self):
        return self.rows("SELECT id, category_override, override_source"
                         " FROM transactions ORDER BY id")

    def income(self):
        return reporting.month_income(self.conn, DAY.year, DAY.month)

    def test_a_charge_linked_to_another_deposit_since_keeps_that_link(self):
        data.link_reimbursement(self.conn, "supper", "first")
        z = self.backup()
        data.unlink_reimbursement(self.conn, "supper", "first")
        data.link_reimbursement(self.conn, "supper", "second")
        pairs, ledger, income = self.pairs(), self.ledger(), self.income()
        out = self.restore(z)
        self.assertEqual(self.pairs(), pairs)
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(self.income(), income)
        self.assert_left_out(out, "reimbursements", 1)
        data.repair_pairs(self.conn)
        self.assertEqual(self.pairs(), pairs)
        self.assertEqual(self.income(), income)

    def test_a_charge_partly_repaid_since_keeps_the_part(self):
        data.link_reimbursement(self.conn, "supper", "first")
        z = self.backup()
        data.unlink_reimbursement(self.conn, "supper", "first")
        add_txn(self.conn, DAY, -31.0, "INVENTED PART", txn_id="part",
                account="chk", primary="INCOME")
        data.link_reimbursements(self.conn, "part", ["supper"], partial=True)
        pairs, income = self.pairs(), self.income()
        self.assertEqual(len(pairs), 1)
        out = self.restore(z)
        self.assertEqual(self.pairs(), pairs)
        self.assertEqual(self.income(), income)
        self.assert_left_out(out, "reimbursements", 1)
        self.assertEqual(float(self.rows(
            "SELECT amount FROM reimbursements")[0][0]), 31.0)

    def test_a_deposit_moved_to_another_charge_stays_there(self):
        data.link_reimbursement(self.conn, "supper", "first")
        z = self.backup()
        add_txn(self.conn, DAY, 73.0, "INVENTED TICKETS", txn_id="tickets")
        data.unlink_reimbursement(self.conn, "supper", "first")
        data.link_reimbursement(self.conn, "tickets", "first")
        pairs, ledger = self.pairs(), self.ledger()
        out = self.restore(z)
        self.assertEqual(self.pairs(), pairs)
        self.assertEqual(self.ledger(), ledger)
        self.assert_left_out(out, "reimbursements", 1)

    def test_a_deposit_shared_with_a_left_out_pair_keeps_its_other_charge(
            self):
        # one deposit repaid two charges; one of them has been repaid by
        # another deposit since, and the other's match was lost
        add_txn(self.conn, DAY, 27.0, "INVENTED TICKETS", txn_id="tickets")
        add_txn(self.conn, DAY, -100.0, "INVENTED BOTH", txn_id="both",
                account="chk", primary="INCOME")
        data.link_reimbursements(self.conn, "both", ["supper", "tickets"])
        z = self.backup()
        for charge in ("supper", "tickets"):
            data.unlink_reimbursement(self.conn, charge, "both")
        data.link_reimbursement(self.conn, "supper", "second")
        self.restore(z)
        self.assertEqual({p[:2] for p in self.pairs()},
                         {("supper", "second"), ("tickets", "both")})
        # 27 of the 100 repaid a charge, the rest is income again
        self.assertEqual(self.income(), 73.0 + 73.0)

    def test_a_pair_the_link_door_made_within_its_slack_comes_back(self):
        # what is left of the deposit is half a dollar short of the charge,
        # which the door itself pairs in full
        add_txn(self.conn, DAY, 40.5, "INVENTED TICKETS", txn_id="tickets")
        add_txn(self.conn, DAY, 60.0, "INVENTED TAXI", txn_id="taxi")
        add_txn(self.conn, DAY, -100.0, "INVENTED BOTH", txn_id="both",
                account="chk", primary="INCOME")
        data.link_reimbursements(self.conn, "both", ["taxi", "tickets"])
        self.assertEqual({p[2] for p in self.pairs()}, {0})
        z = self.backup()
        for charge in ("taxi", "tickets"):
            data.unlink_reimbursement(self.conn, charge, "both")
        # the deposit's other charge was linked again since, as a part
        data.link_reimbursements(self.conn, "both", ["taxi"], partial=True)
        self.restore(z)
        self.assertIn(("tickets", "both"), {p[:2] for p in self.pairs()})

    def test_a_link_the_backup_has_too_rules_out_none_beside_it(self):
        # two parts that together pass the charge by a little, as an older
        # build let them: one is still here, the other was lost
        for i, part in (("first", 40.0), ("second", 33.0)):
            data.link_reimbursements(self.conn, i, ["supper"], partial=True)
            self.conn.execute("UPDATE reimbursements SET amount = %s"
                              " WHERE reimburse_id = %s", (part, i))
            if i == "first":
                data.flag_reimbursement(self.conn, "supper")
        self.conn.execute("INSERT INTO reimburse_flags (txn_id) VALUES"
                          " ('supper') ON CONFLICT DO NOTHING")
        before, z = self.pairs(), self.backup()
        self.conn.execute("DELETE FROM reimbursements"
                          " WHERE reimburse_id = 'second'")
        self.conn.execute("DELETE FROM reimburse_flags")
        self.restore(z)
        self.assertEqual(self.pairs(), before)
        self.assertEqual(self.rows("SELECT txn_id FROM reimburse_flags"),
                         [("supper",)])

    def test_an_archive_older_than_the_link_mark_brings_no_stray_transfer(
            self):
        data.link_reimbursement(self.conn, "supper", "first")
        z = _without(self.backup(), "manual_categories.csv", "link_made")
        data.unlink_reimbursement(self.conn, "supper", "first")
        data.link_reimbursement(self.conn, "supper", "second")
        ledger = self.ledger()
        self.restore(z)
        self.assertEqual(self.ledger(), ledger)

    def test_a_link_lost_since_the_backup_comes_back_with_its_transfer(self):
        data.link_reimbursement(self.conn, "supper", "first")
        z = self.backup()
        pairs, ledger, income = self.pairs(), self.ledger(), self.income()
        data.unlink_reimbursement(self.conn, "supper", "first")
        out = self.restore(z)
        self.assertEqual(self.pairs(), pairs)
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(self.income(), income)
        self.assert_came_back(out, "reimbursements", 1)

    def test_a_repaid_charge_is_not_awaiting_again(self):
        data.flag_reimbursement(self.conn, "supper")
        z = self.backup()
        data.link_reimbursement(self.conn, "supper", "second")
        self.assertEqual(data.pending_reimbursements(self.conn), [])
        out = self.restore(z)
        self.assertEqual(data.pending_reimbursements(self.conn), [])
        self.assert_left_out(out, "reimburse_flags", 1)

    def test_a_lost_awaiting_mark_comes_back(self):
        data.flag_reimbursement(self.conn, "supper")
        z = self.backup()
        self.conn.execute("DELETE FROM reimburse_flags")
        out = self.restore(z)
        self.assertEqual(self.rows("SELECT txn_id FROM reimburse_flags"),
                         [("supper",)])
        self.assert_came_back(out, "reimburse_flags", 1)


class Positions(_Household):

    def setUp(self):
        super().setUp()
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype,"
            " balance_current) VALUES ('brk', 'it1', 'Invented Brokerage',"
            " 'investment', 'brokerage', 8000)")

    def hold(self, symbol, value):
        self.conn.execute(
            "INSERT INTO holdings (account_id, symbol, name, quantity, price,"
            " value, as_of, raw) VALUES ('brk', %s, %s, 1, %s, %s, now(), %s)",
            (symbol, symbol, value, value, jsonb({"cost_basis": 1000})))

    def coin(self, currency):
        self.conn.execute(
            "INSERT INTO crypto_holdings (account_id, currency, quantity,"
            " native_usd, as_of) VALUES ('brk', %s, 1, 5, now())",
            (currency,))

    def test_a_position_sold_since_does_not_come_back_beside_todays(self):
        self.hold("OLDX", 8000)
        self.coin("OLDC")
        z = self.backup()
        self.conn.execute("DELETE FROM holdings")
        self.conn.execute("DELETE FROM crypto_holdings")
        self.hold("NEWX", 8000)
        self.coin("NEWC")
        out = self.restore(z)
        self.assertEqual(self.rows("SELECT symbol FROM holdings"),
                         [("NEWX",)])
        self.assertEqual(self.rows("SELECT currency FROM crypto_holdings"),
                         [("NEWC",)])
        self.assert_left_out(out, "holdings", 1)
        self.assert_left_out(out, "crypto_holdings", 1)

    def test_positions_lost_since_come_back(self):
        self.hold("OLDX", 5000)
        self.hold("OLDY", 3000)
        self.coin("OLDC")
        z = self.backup()
        self.conn.execute("DELETE FROM holdings")
        self.conn.execute("DELETE FROM crypto_holdings")
        out = self.restore(z)
        self.assert_came_back(out, "holdings", 2)
        self.assert_came_back(out, "crypto_holdings", 1)

    def test_a_second_restore_after_the_accounts_merged_adds_nothing(self):
        def household(account, item, symbol):
            c = make_db()
            self.addCleanup(c.close)
            write_config(c)
            c.execute(
                "INSERT INTO items (id, aggregator, institution_id,"
                " institution_name, access_token, tx_update_status) VALUES"
                " (%s, 'plaid', 'ins_x', 'Invented Bank', 'tok',"
                " 'HISTORICAL_UPDATE_COMPLETE')", (item,))
            c.execute(
                "INSERT INTO accounts (id, item_id, name, type, subtype,"
                " mask, balance_current) VALUES (%s, %s, 'Invented"
                " Brokerage', 'investment', 'brokerage', '0042', 900)",
                (account, item))
            c.execute(
                "INSERT INTO holdings (account_id, symbol, name, quantity,"
                " price, value, as_of) VALUES (%s, %s, %s, 1, 900, 900,"
                " now())", (account, symbol, symbol))
            return c
        z = export.build_zip(household("oldacct", "olditem", "OLDX"))
        dest = household("newacct", "newitem", "NEWX")
        restore.restore_zip(dest, z)
        restore.restore_zip(dest, z)
        self.assertEqual([r["symbol"] for r in dest.execute(
            "SELECT symbol FROM holdings WHERE account_id = 'newacct'")],
            ["NEWX"])


class AccountLinks(_Household):

    def setUp(self):
        super().setUp()
        for i in ("card2", "card3"):
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, subtype,"
                " balance_current) VALUES (%s, 'it1', %s, 'credit',"
                " 'credit card', 90)", (i, i))

    def linked(self):
        return self.rows("SELECT group_id::text, account_id"
                         " FROM account_links ORDER BY 2")

    def test_accounts_unlinked_since_stay_two_accounts(self):
        g = links.create(self.conn, ["card", "card2"])
        z = self.backup()
        links.unlink(self.conn, g)
        out = self.restore(z)
        self.assertEqual(list(links.shadow_ids(self.conn)), [])
        self.assert_left_out(out, "account_links", 2)

    def test_accounts_grouped_another_way_since_keep_that_grouping(self):
        g = links.create(self.conn, ["card", "card2"])
        z = self.backup()
        links.unlink(self.conn, g)
        links.create(self.conn, ["card2", "card3"])
        before = self.linked()
        out = self.restore(z)
        self.assertEqual(self.linked(), before)
        self.assert_left_out(out, "account_links", 2)
        # and the account left alone can still be linked
        links.unlink(self.conn, before[0][0])
        links.create(self.conn, ["card", "card3"])

    def test_a_member_lost_with_its_account_rejoins_the_link(self):
        links.create(self.conn, ["card", "card2"])
        z = self.backup()
        before = self.linked()
        self.conn.execute("DELETE FROM accounts WHERE id = 'card2'")
        self.restore(z)
        self.assertEqual(self.linked(), before)

    def test_a_link_lost_with_a_connection_made_again_comes_back(self):
        links.create(self.conn, ["card", "card2"])
        z = self.backup()
        before = self.linked()
        self.conn.execute("DELETE FROM account_links")
        self.conn.execute("UPDATE items SET linked_at = linked_at"
                          " + interval '1 day'")
        out = self.restore(z)
        self.assertEqual(self.linked(), before)
        self.assert_came_back(out, "account_links", 2)


class ReceiptLines(_Household):

    def setUp(self):
        super().setUp()
        add_txn(self.conn, DAY, 19.0, "INVENTED GROCER", txn_id="shop")
        self.rid = str(self.conn.execute(
            "INSERT INTO receipts (txn_id, image, mime, status) VALUES"
            " ('shop', %s, 'image/png', 'parsed') RETURNING id",
            (b"\x89PNG\r\n\x1a\n" + b"0" * 40,)).fetchone()["id"])

    def lines(self, *said):
        self.conn.execute("DELETE FROM receipt_items")
        for n, what in enumerate(said, 1):
            self.conn.execute(
                "INSERT INTO receipt_items (receipt_id, line, description,"
                " amount) VALUES (%s, %s, %s, 1)", (self.rid, n, what))

    def said(self):
        return [r[0] for r in self.rows(
            "SELECT description FROM receipt_items ORDER BY line")]

    def test_a_receipt_read_again_keeps_the_reading_it_has(self):
        self.lines("pears", "rice", "salt", "soap")
        z = self.backup()
        self.lines("pears and rice", "salt")
        out = self.restore(z)
        self.assertEqual(self.said(), ["pears and rice", "salt"])
        self.assertEqual(out.refused.get(("receipt_items", "present")), 4)
        self.assertIn("2 receipt lines", self.told)

    def test_a_receipts_lost_lines_come_back(self):
        self.lines("pears", "rice")
        z = self.backup()
        self.conn.execute("DELETE FROM receipt_items")
        out = self.restore(z)
        self.assertEqual(self.said(), ["pears", "rice"])
        self.assert_came_back(out, "receipt_items", 2)


class WhatHangsOnACharge(_Household):
    """A hold that posted since the backup: the row it was is off the
    ledger, and what the person wrote is on the posted one."""

    def setUp(self):
        super().setUp()
        add_txn(self.conn, DAY, 41.0, "INVENTED FRAMER", txn_id="hold",
                pending=1)

    def post(self):
        add_txn(self.conn, SOON, 41.0, "INVENTED FRAMER", txn_id="posted")
        base._settle_pendings(self.conn, [("posted", "hold")])

    def night(self):
        reanchor.reanchor_stranded(self.conn)

    def test_a_note_rewritten_since_stays_as_rewritten(self):
        data.set_note(self.conn, "hold", "first words")
        z = self.backup()
        self.post()
        data.set_note(self.conn, "posted", "rewritten")
        out = self.restore(z)
        self.night()
        self.assertEqual(self.rows("SELECT txn_id, note"
                                   " FROM transaction_notes"),
                         [("posted", "rewritten")])
        self.assert_left_out(out, "transaction_notes", 1)

    def test_a_lost_note_comes_back_on_the_charge_that_posted(self):
        data.set_note(self.conn, "hold", "first words")
        z = self.backup()
        self.post()
        self.conn.execute("DELETE FROM transaction_notes")
        out = self.restore(z)
        self.assertEqual(self.rows("SELECT txn_id, note"
                                   " FROM transaction_notes"),
                         [("posted", "first words")])
        self.assert_came_back(out, "transaction_notes", 1)

    def test_a_category_cleared_since_does_not_come_back_with_the_hold(self):
        data.set_category(self.conn, "hold", "TRAVEL")
        z = self.backup()
        self.post()
        data.set_category(self.conn, "posted", "")
        out = self.restore(z)
        self.night()
        self.assertEqual(self.rows("SELECT transaction_id, category"
                                   " FROM manual_categories"),
                         [("posted", "")])
        self.assert_left_out(out, "manual_categories", 1)

    def test_a_lost_category_comes_back_on_the_charge_that_posted(self):
        data.set_category(self.conn, "hold", "TRAVEL")
        z = self.backup()
        self.post()
        self.conn.execute("DELETE FROM manual_categories")
        for wiped in (False, True):
            if wiped:
                self.conn.execute("DELETE FROM manual_categories")
                self.conn.execute("UPDATE transactions SET category_override"
                                  " = NULL, override_source = NULL")
            with self.subTest(wiped=wiped):
                out = self.restore(z)
                self.assertEqual(self.rows(
                    "SELECT transaction_id, category"
                    " FROM manual_categories"), [("posted", "TRAVEL")])
                self.assertEqual(self.rows(
                    "SELECT category_override, override_source"
                    " FROM transactions WHERE id = 'posted'"),
                    [("TRAVEL", "user")])
                self.assert_came_back(out, "manual_categories", 1)

    def test_notes_the_backup_has_on_both_rows_are_not_ruled_out(self):
        data.set_note(self.conn, "hold", "first words")
        self.post()
        self.conn.execute(
            "INSERT INTO transaction_notes (txn_id, note) VALUES"
            " ('hold', 'other words') ON CONFLICT DO NOTHING")
        z = self.backup()
        self.conn.execute("DELETE FROM transaction_notes"
                          " WHERE txn_id = 'hold'")
        out = self.restore(z)
        self.assertEqual(out.written.get("transaction_notes"), 1)
        self.assertNotIn("left out of the backup", self.told)
        self.assertIn("no longer in the ledger", self.told)

    def second_copy(self, name):
        """A posted charge retired as the second copy of a live one."""
        add_txn(self.conn, SOON, 58.0, "INVENTED BAKERY", txn_id="old")
        data.set_note(self.conn, "old", "for the party")
        data.set_category(self.conn, "old", "TRAVEL")
        z = self.backup()
        add_txn(self.conn, SOON, 58.0, name, txn_id="new")
        adopt._retire_twin(self.conn, "new", "old")
        self.assertEqual(self.rows("SELECT removed FROM transactions"
                                   " WHERE id = 'old'"), [(1,)])
        self.conn.execute("DELETE FROM transaction_notes")
        self.conn.execute("DELETE FROM manual_categories")
        return z

    def test_a_copy_retired_for_a_live_charge_gives_it_what_comes_back(self):
        z = self.second_copy("INVENTED BAKERY")
        for _again in range(2):
            self.restore(z)
            self.assertEqual(self.rows("SELECT txn_id, note"
                                       " FROM transaction_notes"),
                             [("new", "for the party")])
            self.assertEqual(self.rows("SELECT transaction_id, category"
                                       " FROM manual_categories"),
                             [("new", "TRAVEL")])

    def test_what_lands_on_a_retired_row_alone_is_not_said_put_back(self):
        z = self.second_copy("QQ 0042")
        self.restore(z)
        self.assertEqual(self.rows("SELECT txn_id FROM transaction_notes"),
                         [("old",)])
        self.assertNotIn("put back on", self.told)
        self.assertIn("no longer in the ledger here: 1 category, 1 note",
                      self.told)

    def test_an_order_paid_in_parts_comes_back_on_each_charge(self):
        add_txn(self.conn, DAY, 12.0, "INVENTED STORE", txn_id="part")
        self.conn.execute("INSERT INTO amazon_matches (transaction_id,"
                          " dedup_key) VALUES ('hold', 'order-1'),"
                          " ('part', 'order-1')")
        z = self.backup()
        self.conn.execute("DELETE FROM amazon_matches"
                          " WHERE transaction_id = 'part'")
        self.restore(z)
        self.assertEqual(self.rows("SELECT transaction_id FROM"
                                   " amazon_matches ORDER BY 1"),
                         [("hold",), ("part",)])

    def test_a_link_moved_to_the_posted_charge_is_not_made_twice(self):
        add_txn(self.conn, DAY, -41.0, "INVENTED PAYBACK", txn_id="back",
                account="chk", primary="INCOME")
        data.link_reimbursement(self.conn, "hold", "back")
        z = self.backup()
        self.post()
        self.night()
        before = self.rows("SELECT expense_id, reimburse_id, partial"
                           " FROM reimbursements")
        self.assertEqual([p[:2] for p in before], [("posted", "back")])
        self.restore(z)
        self.night()
        self.assertEqual(self.rows("SELECT expense_id, reimburse_id, partial"
                                   " FROM reimbursements"), before)

    def test_a_store_order_matched_elsewhere_since_explains_one_charge(self):
        add_txn(self.conn, DAY, 41.0, "INVENTED STORE", txn_id="other")
        self.conn.execute("INSERT INTO amazon_matches (transaction_id,"
                          " dedup_key) VALUES ('hold', 'order-1')")
        z = self.backup()
        self.conn.execute("UPDATE amazon_matches SET transaction_id='other'")
        out = self.restore(z)
        self.assertEqual(self.rows("SELECT transaction_id, dedup_key"
                                   " FROM amazon_matches"),
                         [("other", "order-1")])
        self.assert_left_out(out, "amazon_matches", 1)


class BusinessMembers(_Household):

    def setUp(self):
        super().setUp()
        self.biz = str(entities.create_entity(
            self.conn, name="Invented Works LLC", structure="multi_member_llc",
            business_start_date="2030-01-01")["id"])

    def member(self, name, share):
        return str(self.conn.execute(
            "INSERT INTO entity_membership (entity_id, member_name,"
            " ownership_pct) VALUES (%s, %s, %s) RETURNING id",
            (self.biz, name, share)).fetchone()["id"])

    def members(self):
        return self.rows("SELECT member_name, ownership_pct::int"
                         " FROM entity_membership ORDER BY 1")

    def test_a_member_added_again_since_is_one_member(self):
        old = self.member("Pat Example", 60)
        self.conn.execute(
            "INSERT INTO equity_movement (entity_id, kind, amount, date,"
            " member_id) VALUES (%s, 'contribution', 10, %s, %s)",
            (self.biz, DAY, old))
        z = self.backup()
        self.conn.execute("DELETE FROM equity_movement")
        self.conn.execute("DELETE FROM entity_membership")
        new = self.member("Pat Example", 55)
        out = self.restore(z)
        self.assertEqual(self.members(), [("Pat Example", 55)])
        self.assert_left_out(out, "entity_membership", 1)
        # what the archive recorded for them is theirs, under the id here
        self.assertEqual(self.rows("SELECT member_id::text"
                                   " FROM equity_movement"), [(new,)])

    def test_a_share_that_no_longer_fits_is_left_out(self):
        self.member("Pat Example", 60)
        z = self.backup()
        self.conn.execute("DELETE FROM entity_membership")
        self.member("Sam Sample", 70)
        out = self.restore(z)
        self.assertEqual(self.members(), [("Sam Sample", 70)])
        self.assert_left_out(out, "entity_membership", 1)

    def test_one_of_two_members_of_one_name_comes_back(self):
        self.member("Sam", 30)
        lost = self.member("Sam", 20)
        z = self.backup()
        self.conn.execute("DELETE FROM entity_membership WHERE id::text = %s",
                          (lost,))
        out = self.restore(z)
        self.assertEqual(sorted(self.members()), [("Sam", 20), ("Sam", 30)])
        self.assert_came_back(out, "entity_membership", 1)

    def test_a_member_added_again_stands_for_one_of_one_name(self):
        self.member("Sam", 30)
        self.member("Sam", 20)
        z = self.backup()
        self.conn.execute("DELETE FROM entity_membership")
        self.member("Sam", 25)
        out = self.restore(z)
        self.assertEqual(len(self.members()), 2)
        self.assertEqual(out.refused.get(("entity_membership", "present")), 1)

    def test_shares_the_backup_has_past_the_whole_come_back(self):
        lost = [self.member(n, 40) for n in ("Ana", "Ben", "Cal")][1]
        z = self.backup()
        self.conn.execute("DELETE FROM entity_membership WHERE id::text = %s",
                          (lost,))
        out = self.restore(z)
        self.assertEqual(self.members(),
                         [("Ana", 40), ("Ben", 40), ("Cal", 40)])
        self.assert_came_back(out, "entity_membership", 1)

    def test_a_lost_member_comes_back(self):
        self.member("Pat Example", 60)
        self.member("Sam Sample", 40)
        z = self.backup()
        self.conn.execute("DELETE FROM entity_membership"
                          " WHERE member_name = 'Pat Example'")
        out = self.restore(z)
        self.assertEqual(self.members(),
                         [("Pat Example", 60), ("Sam Sample", 40)])
        self.assert_came_back(out, "entity_membership", 1)


class WhatWasLostComesBack(unittest.TestCase):
    """The main reason people restore: a table's rows are gone, their
    parents are not, and nothing has taken their place."""

    # what hangs on a charge, an account, a receipt or a business
    TABLES = ("manual_categories", "transaction_notes", "receipt_items",
              "reimbursements", "reimburse_flags", "business_flags",
              "business_txn_class", "payee_answers", "amazon_matches",
              "costco_matches", "holdings", "crypto_holdings", "liabilities",
              "entity_membership", "equity_movement", "vendor_1099",
              "compliance_obligation", "mileage_log", "receipts")

    def test_every_emptied_child_table_is_filled_again(self):
        from . import roundtrip_builders as rb
        from .test_every_table_round_trips_through_its_lander import (
            fresh_household, keyed)
        for seed in (1, 2):
            conn = fresh_household()
            self.addCleanup(conn.close)
            rb.build(conn, seed)
            z = export.build_zip(conn)
            for table in self.TABLES:
                with self.subTest(seed=seed, table=table):
                    key = rb.IDENTITY[table][1][0]
                    before = keyed(conn, table, key)
                    self.assertTrue(before)
                    conn.execute(f"DELETE FROM {table}")
                    restore.restore_zip(conn, z)
                    self.assertEqual(keyed(conn, table, key), before)

    def test_an_account_deleted_by_mistake_comes_back_with_everything(self):
        from . import roundtrip_builders as rb
        from .test_every_table_round_trips_through_its_lander import (
            fresh_household, keyed)
        conn = fresh_household()
        self.addCleanup(conn.close)
        rb.build(conn, 1)
        z = export.build_zip(conn)
        before = {t: keyed(conn, t, rb.IDENTITY[t][1][0])
                  for t in self.TABLES}
        for r in conn.execute("SELECT id FROM accounts").fetchall():
            for t in ("holdings", "crypto_holdings", "liabilities",
                      "account_links", "transactions"):
                conn.execute(f"DELETE FROM {t} WHERE account_id = %s",
                             (r["id"],))
            conn.execute("DELETE FROM accounts WHERE id = %s", (r["id"],))
        restore.restore_zip(conn, z)
        for t in self.TABLES:
            self.assertEqual(keyed(conn, t, rb.IDENTITY[t][1][0]),
                             before[t], t)


class AHouseholdOfItsOwn(_Household):

    def test_into_an_empty_household_nothing_is_told_or_left_out(self):
        add_txn(self.conn, DAY, 73.0, "INVENTED SUPPER", txn_id="supper")
        add_txn(self.conn, DAY, -73.0, "INVENTED DEPOSIT", txn_id="first",
                account="chk", primary="INCOME")
        data.link_reimbursement(self.conn, "supper", "first")
        data.set_note(self.conn, "supper", "with friends")
        z = self.backup()
        admin = make_db()
        self.addCleanup(admin.close)
        for t in ("accounts", "items"):
            admin.execute(f"DELETE FROM {t}")
        result, out = restore.restore_outcomes(admin, z)
        self.assertEqual(out.refused, {})
        told = " ".join(result.get("_notes") or [])
        self.assertNotIn("left out of the backup", told)
        self.assertNotIn("put back on", told)


if __name__ == "__main__":
    unittest.main()
