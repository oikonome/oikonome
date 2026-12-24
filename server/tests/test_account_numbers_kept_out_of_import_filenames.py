"""An account number in an import's filename stays out of what is kept.

Banks name their exports after the full account number. A folder import
turns the filename into a new account's name — and from the name, the
account's permanent id — and every import records the filename in
import_batches, which leaves the instance through /export and the
portability archive. Only the last four of a run of eight or more digits
may survive, on the way in, on a restore of an older archive, and (by
migration) on records already stored.
"""

import pathlib
import unittest

from oikonome.sync import base as sync_base
from oikonome.sync import batches, export, restore
from oikonome.web import bulk_import

from .bulk_job_util import submit_and_run
from .util import make_db, write_config

FULL = "4000123456789010"        # invented, not a real account number
MIGRATIONS = pathlib.Path(sync_base.__file__).parent.parent / "db" / "migrations"
MIGRATION = MIGRATIONS / "188_import_batch_filename_number_scrub.sql"
NAME_MIGRATION = MIGRATIONS / "189_manual_account_name_number_scrub.sql"
BANK_CSV = (b"Date,Description,Amount\n"
            b"2021-03-01,COFFEE SHOP,-4.50\n"
            b"2021-03-02,PAYCHECK,1500.00\n")


class AccountNumbersKeptOutOfImportFilenames(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.addCleanup(self.conn.close)

    def _filenames(self, conn=None):
        return [r["filename"] for r in (conn or self.conn).execute(
            "SELECT filename FROM import_batches").fetchall()]

    def test_a_number_glued_to_a_word_never_reaches_the_account_name(self):
        for fn in (f"Checking{FULL}.csv", f"Checking_{FULL}_2021.csv",
                   f"{FULL}Checking.csv"):
            name = bulk_import._guess_account_name(fn)
            self.assertNotIn(FULL[-8:], name, fn)
            self.assertNotRegex(name, r"\d{8}")
            self.assertIn("Checking", name, fn)

    def test_no_part_of_a_tax_id_reaches_the_account_name(self):
        """The batch's own file name keeps the last four, so the groups
        before them, left in the name, would spell the rest."""
        for tid in ("123-45-6789", "123 45 6789", "123_45_6789",
                    "12-3456789"):
            fn = f"{tid} checking.csv"
            with self.subTest(fn=fn):
                self.assertEqual(bulk_import._new_account_name(fn),
                                 "Checking")

    def _land(self, *files):
        """Import the files as one folder; the plan and each file's
        account."""
        plan = bulk_import.analyze(self.conn, list(files))
        got = submit_and_run(self.conn, plan["token"], plan["files"])
        self.assertTrue(all(r["ok"] for r in got), got)
        return plan["files"], [r["account_id"] for r in got]

    def test_files_differing_only_in_a_tax_id_are_different_accounts(self):
        one, two = "12-3456789 checking", "98-7654321 checking"
        files, ids = self._land((f"{one}.csv", BANK_CSV),
                                (f"{two}.csv", BANK_CSV),
                                ("checking.csv", BANK_CSV))
        self.assertEqual([f["new_account_name"] for f in files],
                         ["Checking 1", "Checking 2", "Checking"])
        self.assertEqual(len(set(ids)), 3)
        # the next month's files, one at a time and named with the month
        for stem, want in ((two, ids[1]), (one, ids[0])):
            files, got = self._land((f"{stem} 2026.csv", BANK_CSV))
            self.assertEqual((files[0]["account_id"], got), (want, [want]))
        # a third id is a third account
        files, got = self._land(("45-1112223 checking.csv", BANK_CSV))
        self.assertEqual(files[0]["new_account_name"], "Checking 3")
        self.assertNotIn(got[0], ids)
        # and no part of an id is stored beside the batch's own last four
        for r in self.conn.execute(
                "SELECT name, id FROM accounts").fetchall():
            self.assertNotRegex(r["name"] + r["id"], r"\d{2}")
        for r in self.conn.execute(
                "SELECT door, source_hmac FROM account_sources").fetchall():
            self.assertNotRegex(str(dict(r)), "3456789|7654321|6789|4321")

    def test_a_distinct_word_does_not_join_two_tax_ids(self):
        _, first = self._land(("12-3456789 lakeside.csv", BANK_CSV))
        files, second = self._land(("98-7654321 lakeside.csv", BANK_CSV))
        self.assertNotEqual(first, second)
        self.assertEqual(files[0]["new_account_name"], "Lakeside 2")

    def test_an_account_an_earlier_build_named_still_gets_its_file(self):
        aid = bulk_import._ensure_account(self.conn, "123 45 Checking")
        fn = "123-45-6789 checking.csv"
        for _ in range(2):
            files, got = self._land((fn, BANK_CSV))
            self.assertEqual((files[0]["account_id"], got), (aid, [aid]))
        # once it has taken one id's files, another id's are not its own
        # unless the person says so
        plan = bulk_import.analyze(
            self.conn, [("123-45-1111 checking.csv", BANK_CSV)])
        self.assertIn("another id's files", plan["files"][0]["note"])
        got = self._pick(plan, "Checking 1 (a new account)")
        self.assertNotEqual(got[0]["account_id"], aid)

    def _link(self, *accounts):
        self.conn.execute("INSERT INTO items (id, aggregator, institution_name)"
                          " VALUES ('it', 'plaid', 'Example Bank')")
        for aid, name, mask in accounts:
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, mask)"
                " VALUES (%s, 'it', %s, 'depository', %s)", (aid, name, mask))

    def test_an_accounts_last_four_outranks_the_tax_id_beside_it(self):
        """Every account of one business shares its EIN, so the last four
        beside it says which one a file is for, this month and the next."""
        self._link(("op", "Operating", "1234"), ("pay", "Payroll", "5678"),
                   ("tax", "Reserve", "1214"))
        stems = [f"Statement 12-3456789 {d}" for d in ("1234", "5678", "1214")]
        for _ in range(3):
            files, got = self._land(*((f"{s}.csv", BANK_CSV) for s in stems))
            self.assertEqual(got, ["op", "pay", "tax"])
            self.assertEqual([f["account_id"] for f in files], got)

    def test_unlinked_accounts_of_one_tax_id_are_told_apart_by_last_four(self):
        stems = ("12-3456789 Checking 4321", "12-3456789 Checking 8765")
        _, first = self._land(*((f"{s}.csv", BANK_CSV) for s in stems))
        self.assertEqual(len(set(first)), 2)
        files, got = self._land(*((f"{s} 2026.csv", BANK_CSV)
                                  for s in reversed(stems)))
        self.assertEqual(got, first[::-1])
        # a statement's month and day is no account's last four
        _, one = self._land(("98-7654321 Savings 0131.csv", BANK_CSV))
        _, two = self._land(("98-7654321 Savings 0228.csv", BANK_CSV))
        self.assertEqual(one, two)

    def test_a_renamed_account_is_never_offered_to_another_tax_id(self):
        """Its stored name still leads to it, so a file imported under that
        name would land in it."""
        _, (one,) = self._land(("123-45-6789 checking.csv", BANK_CSV))
        self.conn.execute("UPDATE accounts SET display_name = 'Joint'"
                          " WHERE id = %s", (one,))
        self.conn.execute("DELETE FROM txn_id_keys")
        plan = bulk_import.analyze(
            self.conn, [("987-65-4321 checking.csv", BANK_CSV)])
        self.assertEqual([c["name"] for c in plan["files"][0]["choices"]],
                         ["Joint", "Checking 2 (a new account)"])

    def _pick(self, plan, *names):
        """Choose each row's account by the name its choices show."""
        for f, want in zip(plan["files"], names):
            f["account_id"] = next(c["id"] for c in f["choices"]
                                   if c["name"] == want)
        got = submit_and_run(self.conn, plan["token"], plan["files"])
        self.assertTrue(all(r["ok"] for r in got), got)
        return got

    def _ask_after_the_key_is_gone(self):
        one, two = "123-45-6789 checking.csv", "987-65-4321 checking.csv"
        plan = bulk_import.analyze(
            self.conn, [(two, BANK_CSV), (one, BANK_CSV)])
        for f in plan["files"]:
            self.assertEqual((f["account_id"], f["new_account_name"]),
                             (None, ""))
            self.assertEqual([c["name"] for c in f["choices"]][:2],
                             ["Checking 1", "Checking 2"])
            self.assertIn("tax id", f["note"])
        # left unchosen, nothing is imported
        with self.assertRaises(ValueError):
            submit_and_run(self.conn, plan["token"], plan["files"])
        got = self._pick(plan, "Checking 2", "Checking 1")
        self.assertEqual([r["imported"] for r in got], [0, 0])
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM accounts WHERE item_id = 'manual'"
            ).fetchone()["n"], 2)
        # and both are known again, so nobody is asked a second time
        files, ids = self._land((one, BANK_CSV), (two, BANK_CSV))
        self.assertEqual([f["account_id"] for f in files], ids)
        self.assertEqual(ids, [r["account_id"] for r in got][::-1])
        files, _ = self._land(("456-12-7890 checking.csv", BANK_CSV))
        self.assertEqual(files[0]["new_account_name"], "Checking 3")

    def test_after_a_restore_elsewhere_a_tax_ids_account_is_asked_for(self):
        """The new server cannot read which id an account answered to. Making
        a new account would store its whole history twice."""
        self._land(("123-45-6789 checking.csv", BANK_CSV),
                   ("987-65-4321 checking.csv", BANK_CSV))
        data = export.build_zip(self.conn)
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        restore.restore_zip(self.conn, data)
        self._ask_after_the_key_is_gone()

    def test_with_its_key_lost_a_household_is_asked_for_the_account(self):
        self._land(("123-45-6789 checking.csv", BANK_CSV),
                   ("987-65-4321 checking.csv", BANK_CSV))
        self.conn.execute("DELETE FROM txn_id_keys")
        self._ask_after_the_key_is_gone()

    def test_a_tax_id_new_since_the_restore_can_get_a_new_account(self):
        _, (old,) = self._land(("123-45-6789 checking.csv", BANK_CSV))
        self.conn.execute("DELETE FROM txn_id_keys")
        fn = "654-45-0987 checking.csv"
        plan = bulk_import.analyze(self.conn, [(fn, BANK_CSV)])
        got = self._pick(plan, "Checking 2 (a new account)")
        row = self.conn.execute("SELECT id, name FROM accounts WHERE id = %s",
                                (got[0]["account_id"],)).fetchone()
        self.assertNotEqual(row["id"], old)
        self.assertEqual(row["name"], "Checking 2")
        files, ids = self._land((fn, BANK_CSV))
        self.assertEqual(ids, [row["id"]])
        # sent again on its own to have its columns mapped, the file still
        # goes to the account picked for it
        self.assertEqual(bulk_import.picked(
            plan["files"][0]["account_id"], ""), (None, "Checking 2"))
        self.assertEqual(bulk_import.picked("chk", ""), ("chk", ""))

    def test_after_a_restore_an_earlier_builds_account_still_gets_its_file(
            self):
        aid = bulk_import._ensure_account(self.conn, "123 45 Checking")
        self._land(("123-45-6789 checking.csv", BANK_CSV))
        self.conn.execute("DELETE FROM txn_id_keys")
        files, got = self._land(("123-45-6789 checking.csv", BANK_CSV))
        self.assertEqual((files[0]["account_id"], got), (aid, [aid]))

    def test_an_account_two_ids_were_filed_in_together_is_asked_about(self):
        """An earlier build named an account after the part of an EIN it
        kept, so two EINs starting alike filled one account."""
        aid = bulk_import._ensure_account(self.conn, "12 Checking")
        _, got = self._land(("12-3456789 checking.csv", BANK_CSV))
        self.assertEqual(got, [aid])
        plan = bulk_import.analyze(
            self.conn, [("12-9876543 checking.csv", BANK_CSV)])
        self.assertEqual([c["name"] for c in plan["files"][0]["choices"]],
                         ["12 Checking", "Checking 1 (a new account)"])
        got = self._pick(plan, "12 Checking")
        self.assertEqual(got[0]["imported"], 0)
        # answered once
        for ein in ("12-3456789", "12-9876543"):
            files, ids = self._land((f"{ein} checking.csv", BANK_CSV))
            self.assertEqual((files[0]["account_id"], ids), (aid, [aid]))

    def test_a_corrected_answer_gives_up_the_wrong_account(self):
        one, two = "123-45-6789 checking.csv", "987-65-4321 checking.csv"
        self._land((one, BANK_CSV), (two, BANK_CSV))
        self.conn.execute("DELETE FROM txn_id_keys")
        plan = bulk_import.analyze(self.conn, [(one, BANK_CSV)])
        self._pick(plan, "Checking 2")
        plan = bulk_import.analyze(self.conn, [(one, BANK_CSV)])
        plan["files"][0]["account_id"] = self.conn.execute(
            "SELECT id FROM accounts WHERE name = 'Checking 1'"
            ).fetchone()["id"]
        self.assertTrue(submit_and_run(self.conn, plan["token"],
                                       plan["files"])[0]["ok"])
        plan = bulk_import.analyze(self.conn, [(two, BANK_CSV)])
        self.assertEqual([c["name"] for c in plan["files"][0]["choices"]],
                         ["Checking 2", "Checking 3 (a new account)"])

    def test_a_folder_import_keeps_the_number_out_of_the_name_and_id(self):
        fn = f"Vault{FULL}.csv"
        plan = bulk_import.analyze(self.conn, [(fn, BANK_CSV)])
        results = submit_and_run(self.conn, plan["token"], plan["files"])
        self.assertTrue(results[0]["ok"], results)
        acct = self.conn.execute(
            "SELECT id, name FROM accounts WHERE id = %s",
            (results[0]["account_id"],)).fetchone()
        for v in (acct["id"], acct["name"]):
            self.assertNotRegex(v, r"\d{8}")
        for stored in self._filenames():
            self.assertNotIn(FULL, stored)
            self.assertIn("…" + FULL[-4:], stored)

    def test_every_import_records_the_filename_masked(self):
        batches.create(self.conn, "csv", "chk", f"stmt-{FULL}.csv")
        self.assertEqual(self._filenames(), [f"stmt-…{FULL[-4:]}.csv"])

    def test_a_restored_archive_has_its_filenames_masked(self):
        # an archive written before the mask: the record holds it whole
        self.conn.execute(
            "INSERT INTO import_batches (id, source, account_id, filename)"
            " VALUES ('b1', 'csv', 'chk', %s)", (f"stmt-{FULL}.csv",))
        data = export.build_zip(self.conn)
        dest = make_db()
        self.addCleanup(dest.close)
        restore.restore_zip(dest, data)
        self.assertEqual(self._filenames(dest), [f"stmt-…{FULL[-4:]}.csv"])

    def test_the_migration_masks_stored_records_once(self):
        self.conn.execute(
            "INSERT INTO import_batches (id, source, account_id, filename)"
            " VALUES ('b1', 'csv', 'chk', %s), ('b2', 'csv', 'chk',"
            " 'chk_4821_2023.csv'), ('b3', 'csv', 'chk', NULL)",
            (f"a{FULL}b{FULL}.csv",))
        sql = MIGRATION.read_text()
        self.conn.execute(sql)
        got = {r["id"]: r["filename"] for r in self.conn.execute(
            "SELECT id, filename FROM import_batches").fetchall()}
        want = sync_base.mask_long_digits(f"a{FULL}b{FULL}.csv")
        self.assertEqual(got, {"b1": want, "b2": "chk_4821_2023.csv",
                               "b3": None})
        # nothing left to write on a second run
        self.assertEqual(self.conn.execute(sql).rowcount, 0)


    def _manual_account(self, conn, aid, name):
        conn.execute(
            "INSERT INTO items (id, aggregator, institution_name)"
            " VALUES ('manual', 'manual', 'Manual')"
            " ON CONFLICT (tenant_id, id) DO NOTHING")
        conn.execute("INSERT INTO accounts (id, item_id, name, type)"
                     " VALUES (%s, 'manual', %s, 'depository')", (aid, name))

    def test_the_migration_masks_manual_account_names_once(self):
        self._manual_account(self.conn, "manual:csv-old", f"Vault{FULL}")
        self._manual_account(self.conn, "manual:csv-short", "Vault 2023")
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_name)"
            " VALUES ('it-linked', 'plaid', 'Example Bank')")
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type) VALUES"
            " ('pl1', 'it-linked', %s, 'depository')", (f"Linked{FULL}",))
        sql = NAME_MIGRATION.read_text()
        self.conn.execute(sql)
        got = {r["id"]: r["name"] for r in self.conn.execute(
            "SELECT id, name FROM accounts").fetchall()}
        self.assertEqual(got["manual:csv-old"],
                         sync_base.mask_long_digits(f"Vault{FULL}"))
        self.assertEqual(got["manual:csv-short"], "Vault 2023")
        # a bank-linked account's name is the bank's, not a file's
        self.assertEqual(got["pl1"], f"Linked{FULL}")
        self.assertEqual(self.conn.execute(sql).rowcount, 0)

    def test_a_restored_manual_account_name_is_masked_and_its_id_rekeyed(
            self):
        """An archive written before hand-made ids were re-keyed brings
        the account under the id that spells the number; it lands under
        one keeping the last four, as `oikonome migrate` moves the stored
        ones, and nothing the restore reports spells the number."""
        aid = f"manual:csv-vault{FULL}"
        self._manual_account(self.conn, aid, f"Vault{FULL}")
        data = export.build_zip(self.conn)
        dest = make_db()
        self.addCleanup(dest.close)
        counts = restore.restore_zip(dest, data)
        self.assertIsNone(dest.execute(
            "SELECT 1 FROM accounts WHERE id = %s", (aid,)).fetchone())
        row = dest.execute(
            "SELECT id, name FROM accounts WHERE id = %s",
            (f"manual:csv-vault-{FULL[-4:]}",)).fetchone()
        self.assertEqual(row["name"], f"Vault…{FULL[-4:]}")
        notes = " ".join(counts.get("_notes") or [])
        self.assertNotIn(FULL, notes)


if __name__ == "__main__":
    unittest.main()
