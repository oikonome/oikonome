"""A restore onto statements the household has already re-imported keeps
what the person decided about each charge and account.

A file row's id is a hash of its line, so a household that sets up a new
install, imports its bank's CSV again and then restores its backup already
holds the backup's transaction ids, and its accounts under theirs. The
restore keeps a held row, but the row was re-created from the file and
knows nothing of what the person said about it: which business the charge
is booked to, whose it is, which business the whole account belongs to.
Those are taken from the backup where the held row has none. The rows
hanging off a charge (the owner's contribution recorded for it) land
either way, so without this the cost leaves the business's books while the
contribution that paid for it stays.

An answer the household gave here is never replaced. Every name and
amount is invented."""

import unittest

from oikonome.engine import books, budget, entities, equity
from oikonome.engine.compat import jsonb
from oikonome.sync import csvimport, export, reanchor, restore

from .util import add_txn, make_db, write_config

CSV = ("Date,Description,Amount\n"
       "2026-03-04,INVENTED PAPER GOODS,-61.00\n"
       "2026-03-05,INVENTED TILE SHOP,-37.00\n"
       "2026-03-06,INVENTED LAMP STORE,-23.00\n")
MAP = {"date": 0, "name": 1, "amount": 2}
YEAR = 2026


class Base(unittest.TestCase):
    def household(self):
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        csvimport.import_csv(conn, "card", CSV, MAP)
        return conn

    def ids(self, conn) -> dict:
        return {r["name"]: r["id"] for r in conn.execute(
            "SELECT id, name FROM transactions").fetchall()}

    def business(self, conn, name="Invented Studio LLC") -> str:
        return str(entities.create_entity(
            conn, name=name, structure="single_member_llc")["id"])

    def person(self, conn, name="Robin") -> str:
        return str(conn.execute(
            "INSERT INTO household_members (name, colour, sort)"
            " VALUES (%s, '#336699', 1) RETURNING id", (name,)).fetchone()["id"])

    def row(self, conn, tid) -> dict:
        return conn.execute(
            "SELECT entity_id::text AS entity_id, people_override,"
            " owner_override FROM transactions WHERE id = %s",
            (tid,)).fetchone()


class AHeldChargeTakesWhatThePersonSaid(Base):
    def test_a_fronted_cost_and_its_contribution_come_back_together(self):
        src = self.household()
        ent = self.business(src)
        tid = self.ids(src)["INVENTED PAPER GOODS"]
        equity.contribute_expense(src, ent, tid)
        want = equity.capital_summary(src, ent)

        dest = self.household()
        self.assertIn(tid, self.ids(dest).values())
        got = restore.restore_zip(dest, export.build_zip(src))

        self.assertEqual(self.row(dest, tid)["entity_id"], ent)
        self.assertEqual(equity.capital_summary(dest, ent), want)
        self.assertIn("1 transaction already here took its business or "
                      "people from the backup", got["_notes"])

    def test_whose_a_charge_is_comes_back(self):
        src = self.household()
        who = self.person(src)
        ids = self.ids(src)
        edit = [{"member": who, "pct": 100}]
        src.execute("UPDATE transactions SET people_override = %s"
                    " WHERE id = %s",
                    (jsonb(edit), ids["INVENTED TILE SHOP"]))
        src.execute("UPDATE transactions SET owner_override = 'Robin'"
                    " WHERE id = %s", (ids["INVENTED LAMP STORE"],))
        dest = self.household()
        restore.restore_zip(dest, export.build_zip(src))
        self.assertEqual(self.row(
            dest, ids["INVENTED TILE SHOP"])["people_override"], edit)
        self.assertEqual(self.row(
            dest, ids["INVENTED LAMP STORE"])["owner_override"], "Robin")
        self.assertIsNone(self.row(
            dest, ids["INVENTED PAPER GOODS"])["people_override"])

    def test_an_answer_given_here_is_kept(self):
        src = self.household()
        ids = self.ids(src)
        theirs, tid = self.business(src), ids["INVENTED PAPER GOODS"]
        entities.assign_transaction(src, tid, theirs)
        who = self.person(src)
        src.execute("UPDATE transactions SET people_override = %s,"
                    " owner_override = 'Robin' WHERE id = %s",
                    (jsonb([{"member": who, "pct": 100}]), tid))
        dest = self.household()
        ours = self.business(dest, "Invented Workshop LLC")
        entities.assign_transaction(dest, tid, ours)
        shared = [{"member": None, "pct": 100}]
        dest.execute("UPDATE transactions SET people_override = %s"
                     " WHERE id = %s", (jsonb(shared), tid))
        restore.restore_zip(dest, export.build_zip(src))
        got = self.row(dest, tid)
        self.assertEqual(got["entity_id"], ours)
        self.assertEqual(got["people_override"], shared)
        self.assertIsNone(got["owner_override"])

    def test_what_was_cleared_on_the_posted_charge_stays_cleared(self):
        """A hold that settled let go of its answers to the posted charge.
        Written back onto the hold by an older backup, they would cross
        again in the night and undo what the person has cleared since."""
        conn = self.household()
        ent = self.business(conn)
        who = jsonb([{"member": self.person(conn), "pct": 100}])
        add_txn(conn, "2026-03-07", 41.00, "INVENTED FRAME SHOP",
                txn_id="feed-hold", pending=1)
        conn.execute("UPDATE transactions SET entity_id = %s,"
                     " people_override = %s, category_override = 'TRAVEL',"
                     " override_source = 'user' WHERE id = 'feed-hold'",
                     (ent, who))
        backup = export.build_zip(conn)
        # it posts, the posted row takes the answers, and they are cleared
        add_txn(conn, "2026-03-08", 41.00, "INVENTED FRAME SHOP",
                txn_id="feed-posted")
        conn.execute("UPDATE transactions SET pending_transaction_id ="
                     " 'feed-hold' WHERE id = 'feed-posted'")
        conn.execute("UPDATE transactions SET removed = 1, entity_id = NULL,"
                     " people_override = NULL, category_override = NULL,"
                     " override_source = NULL WHERE id = 'feed-hold'")
        restore.restore_zip(conn, backup)
        reanchor.reanchor_stranded(conn)
        got = self.row(conn, "feed-posted")
        self.assertIsNone(got["entity_id"])
        self.assertIsNone(got["people_override"])
        self.assertIsNone(conn.execute(
            "SELECT category_override FROM transactions"
            " WHERE id = 'feed-posted'").fetchone()["category_override"])

    def test_a_second_restore_changes_nothing_and_says_nothing(self):
        src = self.household()
        entities.assign_transaction(
            src, self.ids(src)["INVENTED PAPER GOODS"], self.business(src))
        data = export.build_zip(src)
        dest = self.household()
        restore.restore_zip(dest, data)
        again = restore.restore_zip(dest, data)
        self.assertNotIn("took its business",
                         " ".join(again.get("_notes") or []))


class AHeldAccountTakesItsBusiness(Base):
    def source(self):
        src = self.household()
        ent = self.business(src)
        entities.assign_account(src, "card", ent)
        return src, ent

    def test_the_business_books_come_back(self):
        src, ent = self.source()
        want = books.entity_transactions(src, ent, YEAR)
        self.assertEqual(len(want), 3)
        dest = self.household()
        got = restore.restore_zip(dest, export.build_zip(src))
        self.assertEqual({t["id"] for t in
                          books.entity_transactions(dest, ent, YEAR)},
                         {t["id"] for t in want})
        self.assertIn("1 account already here took its business from the "
                      "backup", got["_notes"])

    def test_a_business_chosen_here_is_kept(self):
        src, _ent = self.source()
        dest = self.household()
        ours = self.business(dest, "Invented Workshop LLC")
        entities.assign_account(dest, "card", ours)
        restore.restore_zip(dest, export.build_zip(src))
        self.assertEqual(str(dest.execute(
            "SELECT entity_id FROM accounts WHERE id = 'card'"
            ).fetchone()["entity_id"]), ours)

    def test_what_was_returned_to_personal_since_the_backup_stays_so(self):
        """No booking is also what "personal" is stored as, so an older
        backup does not undo it: neither into a business still open, nor
        into an archived one, whose books no person can change."""
        for archived in (False, True):
            conn = self.household()
            ent = self.business(conn)
            entities.assign_account(conn, "card", ent)
            whole = export.build_zip(conn)
            entities.assign_account(conn, "card", None)
            tid = self.ids(conn)["INVENTED PAPER GOODS"]
            entities.assign_transaction(conn, tid, ent)
            one = export.build_zip(conn)
            entities.assign_transaction(conn, tid, None)
            if archived:
                entities.archive_entity(conn, ent)
            for data, said in (
                    (whole, "1 account already here stayed personal"),
                    (one, "1 transaction already here kept the books")):
                with self.subTest(archived=archived, said=said):
                    got = restore.restore_zip(conn, data)
                    self.assertEqual(
                        books.entity_transactions(conn, ent, YEAR), [])
                    notes = " ".join(got["_notes"])
                    self.assertIn(said, notes)
                    # which of the two is newer is not known here
                    self.assertNotIn("later", notes)
                    self.assertIn("assign it again under the business",
                                  notes)

    def test_a_charge_kept_out_leaves_its_contribution_out(self):
        """The owner's contribution is the other half of the cost it paid:
        landed without the cost it is capital from nothing. The books stay
        as they are however the charge came to be elsewhere here."""
        def returned(conn, ent, tid):
            entities.assign_transaction(conn, tid, None)

        def returned_with_its_account(conn, ent, tid):
            entities.assign_account(conn, "card", None)

        def moved(conn, ent, tid):
            entities.assign_transaction(
                conn, tid, self.business(conn, "Invented Workshop LLC"))
        for change, whole in ((returned, False), (moved, False),
                              (returned_with_its_account, True)):
            with self.subTest(change=change.__name__):
                conn = self.household()
                ent = self.business(conn)
                tid = self.ids(conn)["INVENTED PAPER GOODS"]
                if whole:
                    entities.assign_account(conn, "card", ent)
                    equity.record_movement(
                        conn, ent, kind="contribution", amount=61,
                        date="2026-03-04", txn_id=tid)
                else:
                    equity.contribute_expense(conn, ent, tid)
                data = export.build_zip(conn)
                change(conn, ent, tid)
                for m in equity.list_movements(conn, ent):
                    equity.delete_movement(conn, m["id"], ent)
                want = equity.capital_summary(conn, ent)
                got = restore.restore_zip(conn, data)
                self.assertEqual(equity.list_movements(conn, ent), [])
                self.assertEqual(equity.capital_summary(conn, ent), want)
                self.assertIn("1 business movement left out: its charge is "
                              "not in that business here",
                              " ".join(got["_notes"]))

    def test_a_movement_the_backup_itself_held_apart_from_its_charge_lands(
            self):
        """Moving a charge leaves its record behind until a person deletes
        it: the backup's own books come back as they were."""
        src = self.household()
        ent = self.business(src)
        tid = self.ids(src)["INVENTED PAPER GOODS"]
        equity.contribute_expense(src, ent, tid)
        entities.assign_transaction(src, tid, None)
        dest = self.household()
        restore.restore_zip(dest, export.build_zip(src))
        self.assertEqual(equity.capital_summary(dest, ent),
                         equity.capital_summary(src, ent))
        self.assertEqual(len(equity.list_movements(dest, ent)), 1)

    def test_a_charge_stays_with_the_business_its_account_was_given_here(
            self):
        """No business of its own is not none: it has its account's. One
        the backup has in the same business takes the charge's own."""
        src = self.household()
        theirs = self.business(src)
        tid = self.ids(src)["INVENTED PAPER GOODS"]
        entities.assign_transaction(src, tid, theirs)
        dest = self.household()
        ours = self.business(dest, "Invented Workshop LLC")
        entities.assign_account(dest, "card", ours)
        restore.restore_zip(dest, export.build_zip(src))
        self.assertIsNone(self.row(dest, tid)["entity_id"])
        self.assertEqual(len(books.entity_transactions(dest, ours, YEAR)), 3)

        shop = self.business(src, "Invented Shop LLC")
        entities.assign_account(src, "card", shop)
        again = self.household()
        restore.restore_zip(again, export.build_zip(src))
        self.assertEqual(self.row(again, tid)["entity_id"], theirs)

    def test_a_business_the_backup_brings_archived_keeps_its_books(self):
        src, ent = self.source()
        entities.archive_entity(src, ent)
        dest = self.household()
        restore.restore_zip(dest, export.build_zip(src))
        self.assertEqual(len(books.entity_transactions(dest, ent, YEAR)), 3)

    def test_an_account_that_joins_a_business_is_no_longer_the_pinned_one(
            self):
        """The accounts page refuses a pinned primary checking that is a
        business's, so assigning one drops the pin; the restore too."""
        src, _ent = self.source()
        dest = self.household()
        write_config(dest, checking_account_id="card")
        restore.restore_zip(dest, export.build_zip(src))
        self.assertNotIn("checking_account_id", budget.load_config(dest))


if __name__ == "__main__":
    unittest.main()
