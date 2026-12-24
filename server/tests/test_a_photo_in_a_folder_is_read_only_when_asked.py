"""A photo in a picked folder is listed, and read only when the person asks.

What breaks if these fail: a folder of statements usually holds pictures
too — a W-2 photographed on a phone among a hundred holiday snaps. The
plan door lists each photo it is sent as its own kind, so an older app
that still uploads photos gets a greyed row and sends nothing on. Nothing
about a photo is opened to build the plan: a reader that ran unasked would
send every picture in the folder to the vision model and spend the hour's
analyses on them.

Current apps no longer send a photo to the plan door at all; how they draw
its row and hand it to the reader only on a press is driven under node in
test_a_folder_drop_acts_only_on_its_own_files.
"""

import pathlib
import re
import unittest
from unittest import mock

from oikonome.web import bulk_import
from oikonome.web.schemas.imports import BulkAnalysis

from .util import make_db, write_config

PHOTOS = ["IMG_20240102_101500.jpg", "1000012345.JPEG", "scan.png",
          "page.webp", "moving.gif", "IMG_0042.HEIC", "trip/beach.jpg"]
CSV = (b"Date,Description,Amount\n2021-03-01,COFFEE SHOP,-4.50\n"
       b"2021-03-02,PAYCHECK,1500.00\n2021-03-03,GROCERY,-88.10\n")


class PlanListsPhotosWithoutReadingThem(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _plan(self, files):
        """The plan, built with every reader and every way to start a
        child process armed to fail the test."""
        with mock.patch("oikonome.engine.llm_categorize._chat") as chat, \
             mock.patch("oikonome.engine.taxdocs.analyze") as reader, \
             mock.patch("oikonome.engine.taxdocs.parse") as parse, \
             mock.patch("oikonome.engine.receipts._shrink_image") as shrink, \
             mock.patch("oikonome.sync.pdfimport.extract_text") as text, \
             mock.patch("subprocess.Popen") as popen, \
             mock.patch("subprocess.run") as run:
            plan = bulk_import.analyze(self.conn, files)
        for name, m in (("a model", chat), ("the tax reader", reader),
                        ("the tax parser", parse), ("an image decode", shrink),
                        ("a PDF text read", text), ("a child process", popen),
                        ("a child process", run)):
            self.assertFalse(m.called, f"building the plan used {name}")
        return plan

    def test_each_photo_is_its_own_kind_and_skipped(self):
        plan = self._plan([(n, b"\xff\xd8 never decoded " + n.encode())
                           for n in PHOTOS])
        rows = {p["name"]: p for p in plan["files"]}
        for n in PHOTOS:
            r = rows[n]
            self.assertEqual(r["kind"], "photo", n)
            self.assertEqual(r["action"], "skip", n)
            self.assertIsNone(r["account_id"], n)
            self.assertEqual(r["new_account_name"], "", n)
            self.assertIn("photo", r["note"])
            self.assertNotIn("unsupported", r["note"])

    def test_a_photo_is_never_the_kind_older_apps_send_on_their_own(self):
        """Both released apps hand a row of kind "tax document" to the
        reader the moment the plan arrives; a photo must never carry it."""
        plan = self._plan([(n, b"x") for n in PHOTOS])
        self.assertNotIn("tax document", {p["kind"] for p in plan["files"]})

    def test_a_file_that_is_no_photo_is_still_unsupported(self):
        plan = self._plan([("notes.txt", b"hello"), ("clip.mov", b"\0\0")])
        for p in plan["files"]:
            self.assertEqual(p["kind"], "unsupported")
            self.assertIn("unsupported file type", p["note"])

    def test_a_photo_beside_other_files_leaves_their_rows_alone(self):
        """The export archive and the statement plan as they do alone, so
        a photo does not change what the apps do with them."""
        files = [("export.zip", b"PK not an archive"),
                 ("bank_2021.csv", CSV)]
        alone = self._plan(files)["files"]
        mixed = self._plan(files + [("IMG_1.jpg", b"\xff\xd8")])["files"]
        self.assertEqual(mixed[:2], alone)
        self.assertEqual(mixed[2]["kind"], "photo")
        self.assertEqual(mixed[2]["index"], 2)

    def test_the_plan_with_photos_fits_the_documented_shape(self):
        plan = self._plan([("IMG_1.jpg", b"\xff\xd8"),
                           ("bank_2021.csv", CSV)])
        BulkAnalysis.model_validate(plan)


class APhotoIsNeverRoutedByItsName(unittest.TestCase):
    """A camera file named "IMG_1040.JPG" is a photo, not a Form 1040:
    neither screen hands a photo to the tax card by its file name."""

    def test_both_screens_leave_photos_out_of_the_name_match(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        for rel in ("webapp/src/pages/Import.tsx",
                    "mobile/src/app/imports.tsx"):
            src = (root / rel).read_text()
            self.assertRegex(
                src, r"isTaxDoc = \(f: \w+\) => !PHOTO_NAME_RE\.test\(f\.name\)",
                rel)

    def test_the_clients_photo_extensions_are_the_servers(self):
        """A photo the client keeps back is exactly one the server would
        list as a photo row."""
        root = pathlib.Path(__file__).resolve().parents[2]
        for rel in ("webapp/src/lib/importDrop.ts",
                    "mobile/src/lib/importDrop.ts"):
            src = (root / rel).read_text()
            m = re.search(r"PHOTO_NAME_RE = /(.+)/i;", src)
            self.assertIsNotNone(m, rel)
            rx = re.compile(m.group(1), re.I)
            for ext in bulk_import.PHOTO_EXTS:
                self.assertTrue(rx.search("x" + ext), (rel, ext))
            for ext in (".pdf", ".csv", ".zip", ".mov"):
                self.assertFalse(rx.search("x" + ext), (rel, ext))
            self.assertIn(bulk_import.PHOTO_NOTE, src, rel)


if __name__ == "__main__":
    unittest.main()
