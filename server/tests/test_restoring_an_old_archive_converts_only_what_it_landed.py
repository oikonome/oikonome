"""An archive written before the household had people carries owner labels
instead; a restore turns them into people and hand edits. It converts
only what that archive landed: a label left on a row the household
already held is the household's own leftover, which its upgrade already
converted and a person may since have renamed, archived or cleared, so
reading it again would add a duplicate person and pin charges to them."""

from __future__ import annotations

import csv
import io
import unittest
import zipfile

from oikonome.engine import people
from oikonome.sync import export, restore

from .util import TODAY, add_txn, make_db, write_config

_PEOPLE_MEMBERS = ("household_members.csv", "member_roles.csv",
                   "person_rules.csv", "card_users.csv")
_PEOPLE_COLUMNS = ("people_override", "default_member_id",
                   "default_member_set_at")


def _before_people(full: bytes) -> bytes:
    """The archive as a build older than people wrote it: no people
    members, and no people columns on the accounts or the ledger."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(full)) as src, \
            zipfile.ZipFile(buf, "w") as dst:
        for n in src.namelist():
            if n in _PEOPLE_MEMBERS:
                continue
            data = src.read(n)
            if n in ("accounts.csv", "transactions.csv"):
                rows = list(csv.DictReader(io.StringIO(data.decode())))
                cols = [c for c in csv.DictReader(
                    io.StringIO(data.decode())).fieldnames
                    if c not in _PEOPLE_COLUMNS]
                out = io.StringIO()
                w = csv.DictWriter(out, cols, extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)
                data = out.getvalue().encode()
            dst.writestr(n, data)
    return buf.getvalue()


class AnOldArchiveConvertsOnlyWhatItLanded(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        c = self.conn
        c.execute("UPDATE accounts SET owner = 'Avery' WHERE id = 'card'")
        # charges on Avery's own card, and on the shared checking account
        self.own = add_txn(c, TODAY, 21.0, "CORNER GYM",
                           primary="PERSONAL_CARE", account="card")
        self.chk = add_txn(c, TODAY, 13.0, "CONTOSO MARKET",
                           primary="FOOD_AND_DRINK", account="chk")
        self.chk2 = add_txn(c, TODAY, 8.0, "FABRIKAM BOOKS",
                            primary="GENERAL_MERCHANDISE", account="chk")
        c.execute("UPDATE transactions SET owner_override = 'Avery' "
                  "WHERE id = ANY(%s)", ([self.own, self.chk, self.chk2],))
        self.archive = _before_people(export.build_zip(c))
        # the household's own upgrade: what migrations 241 and 242 did
        people.from_owner_labels(c)
        people.overrides_as_edits(c)
        self.avery = str(c.execute("SELECT id FROM household_members"
                                   ).fetchone()["id"])

    def members(self):
        return sorted((r["name"], r["archived_at"] is not None)
                      for r in self.conn.execute(
                          "SELECT name, archived_at FROM household_members"))

    def edits(self):
        return {r["id"]: r["people_override"] for r in self.conn.execute(
            "SELECT id, people_override FROM transactions")}

    def test_a_renamed_person_and_a_cleared_edit_survive_a_merge_restore(self):
        people.update(self.conn, self.avery, name="Ava")
        # the person sends one charge back to the rules; its label stays
        self.conn.execute("UPDATE transactions SET people_override = NULL "
                          "WHERE id = %s", (self.chk2,))
        before = self.edits()
        self.assertIsNotNone(before[self.chk])
        restore.restore_zip(self.conn, self.archive)
        self.assertEqual(self.members(), [("Ava", False)])
        self.assertEqual(self.edits(), before)

    def test_an_archived_person_of_the_same_name_is_not_made_again(self):
        # the household archived Avery and later closed the card; the old
        # backup brings the card back with its label
        self.conn.execute("UPDATE transactions SET people_override = NULL")
        self.conn.execute("DELETE FROM transactions WHERE account_id = "
                          "'card'")
        self.conn.execute("UPDATE accounts SET default_member_id = NULL, "
                          "default_member_set_at = NULL")
        people.archive(self.conn, self.avery)
        self.conn.execute("DELETE FROM accounts WHERE id = 'card'")
        restore.restore_zip(self.conn, self.archive)
        self.assertTrue(self.conn.execute(
            "SELECT 1 FROM accounts WHERE id = 'card'").fetchone())
        self.assertEqual(self.members(), [("Avery", True)])

    def test_what_the_archive_lands_still_converts(self):
        # a household that lost the card: the archive's card and its
        # charge land, and their labels become the person's answers
        self.conn.execute("DELETE FROM transactions WHERE account_id = "
                          "'card'")
        self.conn.execute("DELETE FROM accounts WHERE id = 'card'")
        people.update(self.conn, self.avery, name="Ava")
        restore.restore_zip(self.conn, self.archive)
        made = {r["name"]: str(r["id"]) for r in self.conn.execute(
            "SELECT id, name FROM household_members")}
        self.assertEqual(sorted(made), ["Ava", "Avery"])
        r = self.conn.execute("SELECT default_member_id FROM accounts "
                              "WHERE id = 'card'").fetchone()
        self.assertEqual(str(r["default_member_id"]), made["Avery"])
        # the landed charge on the person's own card keeps following it
        self.assertIsNone(self.edits()[self.own])


if __name__ == "__main__":
    unittest.main()
