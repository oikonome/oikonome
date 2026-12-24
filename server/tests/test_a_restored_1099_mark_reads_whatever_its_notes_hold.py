"""A 1099 mark keeps, in `merged_from`, what was said about each payee
merged into it, and a merge, a rename or an undo reads those notes by key.
An archive may hold a damaged or edited note: the restore drops what cannot
be read, so the mark is still followed, and keeps four digits of any tax
number, there as in the mark's own column. A note this app wrote lands as it
was.
"""

import csv
import io
import json
import unittest
import uuid
import zipfile

from oikonome.engine import selfemploy
from oikonome.sync import restore

from .util import make_db, write_config

SAID = {"reportable": True, "tin_last4": "4321", "note": None}
WHOLE = [
    {"own": SAID},
    {"from": "Old Name", "id": str(uuid.uuid4()), "raws": ["OLD NAME"],
     "had_into": True, "mark": {**SAID, "note": "by check"}},
    {"from": "Quiet Co", "id": None, "raws": ["QUIET"], "had_into": True,
     "mark": None},
    {"moved_to": []}]
OLDER = [
    {"from": "Old Name", "id": str(uuid.uuid4()), "raws": ["OLD NAME"],
     "had_into": True, "mark": {"reportable": True, "tin_last4": None},
     "into_prior": {"reportable": False, "tin_last4": "8765"}},
    {"numbers": [{"tin": "8765", "payee": "Old Name", "raws": ["OLD NAME"],
                  "sure": True, "or": [["Other Co", ["OTHER"]]]}]}]
DAMAGED = (
    [{"own": None}, {"from": "x"}],
    [{"own": "yes"}, {"from": "x", "id": 5, "raws": "x", "mark": SAID}],
    [{"own": {"reportable": True}}, {"from": ["x"], "raws": [], "mark": {}}],
    [{"own": {"spoken": True}}, {"from": "x", "raws": [1], "mark": 7}],
    [{"from": "x", "raws": [{}], "had_into": True, "into_prior": 3}],
    [{"from": None}, {"numbers": 4}, {"numbers": [3, {"tin": "1"}]}],
    [{"known": True}, {"moved_to": "x"}, 7, None, "x"],
    [{"numbers": [{"tin": "4321", "payee": "x", "raws": ["X"],
                   "or": [["y"], 3]}]}],
)


class RestoredVendorNotes(unittest.TestCase):
    def _restored(self, notes, tin="4321", merchant=None, live=None):
        """A household after a restore of one mark with these notes."""
        conn = make_db()
        self.addCleanup(conn.close)
        write_config(conn)
        if live:
            conn.execute("INSERT INTO merchants (id, name, plaid_entity_id) "
                         "VALUES (%s, 'Old Name', 'ent-old')", (live,))
        ent, mid = str(uuid.uuid4()), str(uuid.uuid4())
        members = {
            "merchants.csv": [["id", "name", "plaid_entity_id"],
                              [mid, "Shape Electric", ""],
                              *([[merchant, "Old Name", "ent-old"]]
                                if merchant else [])],
            "business_entity.csv": [["id", "name", "structure"],
                                    [ent, "Sample LLC",
                                     "single_member_llc"]],
            "vendor_1099.csv": [
                ["id", "entity_id", "merchant", "reportable", "tin_last4",
                 "merchant_id", "merged_from"],
                [str(uuid.uuid4()), ent, "Shape Electric", "true", tin, mid,
                 json.dumps(notes)]]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, rows in members.items():
                out = io.StringIO()
                csv.writer(out).writerows(rows)
                z.writestr(name, out.getvalue())
        restore.restore_zip(conn, buf.getvalue())
        return conn, mid, conn.execute(
            f"SELECT {selfemploy._MARK_COLS} FROM vendor_1099").fetchone()

    def test_notes_this_app_wrote_land_as_they_were(self):
        for notes in (WHOLE, OLDER, [{"known": True}]):
            with self.subTest(notes=notes):
                self.assertEqual(self._restored(notes)[2]["merged_from"],
                                 notes)

    def test_a_damaged_note_never_breaks_a_merge_or_its_undo(self):
        for notes in DAMAGED:
            with self.subTest(notes=notes):
                conn, mid, _ = self._restored(notes)
                new = str(uuid.uuid4())
                conn.execute("INSERT INTO merchants (id, name) "
                             "VALUES (%s, 'New Name')", (new,))
                selfemploy.vendor_totals(
                    conn, conn.execute("SELECT id FROM business_entity"
                                       ).fetchone()["id"], 2026)
                with conn.transaction():
                    selfemploy.follow_merchant_rename(
                        conn, "Shape Electric", [mid], ["SHAPE"],
                        (new, "New Name"))
                with conn.transaction():
                    selfemploy.unfollow_merchant_rename(
                        conn, "SHAPE", "Shape Electric",
                        holders=selfemploy.number_holders(conn))
                self.assertEqual(conn.execute(
                    "SELECT tin_last4 FROM vendor_1099").fetchone()[
                        "tin_last4"], "4321")

    def test_a_whole_tax_number_keeps_its_last_four(self):
        full = "900-65-4321"
        said = {"reportable": True, "tin_last4": full, "note": None}
        _, _, row = self._restored(
            [{"own": said}, {"from": "Old Name", "id": None,
                             "raws": ["OLD NAME"], "mark": said,
                             "into_prior": said},
             {"numbers": [{"tin": full, "payee": "Old Name",
                           "raws": ["OLD NAME"], "sure": True}]}], tin=full)
        self.assertEqual(row["tin_last4"], "4321")
        text = json.dumps(row["merged_from"])
        self.assertNotIn("900", text)
        self.assertEqual(text.count("4321"), 4)

    def test_a_part_names_the_merchant_the_household_holds(self):
        theirs, ours = str(uuid.uuid4()), str(uuid.uuid4())
        _, _, row = self._restored(
            [{"own": SAID}, {"from": "Old Name", "id": theirs,
                             "raws": ["OLD NAME"], "had_into": True,
                             "mark": SAID}], merchant=theirs, live=ours)
        self.assertEqual(row["merged_from"][1]["id"], ours)


if __name__ == "__main__":
    unittest.main()
