"""A photo in a picked folder is listed, and read only when the person asks.

What breaks if these fail: a folder of statements usually holds pictures
too — a W-2 photographed on a phone among a hundred holiday snaps. The
plan lists each photo as its own kind so both apps can offer "Read as tax
document" on it. Nothing about a photo is opened to build the plan, and
neither app hands one to the tax reader until that button is pressed on
that row: a reader that ran unasked would send every picture in the folder
to the vision model and spend the hour's analyses on them.

The client half is source-shaped, like the other client-shape tests here:
what is protected is where in the markup the hand-off is made.
"""

import pathlib
import re
import unittest
from unittest import mock

import oikonome
from oikonome.web import bulk_import
from oikonome.web.schemas.imports import BulkAnalysis

from .util import make_db, write_config

ROOT = pathlib.Path(oikonome.__file__).parent.parent.parent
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


def _read(rel: str) -> str:
    return (ROOT / rel).read_text()


def _block(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


class ClientsReadAPhotoOnlyOnThePress:
    """Shared by the web page and the phone screen."""
    path = ""
    press = ""            # the attribute a press is wired with

    def setUp(self):
        try:
            self.src = _read(self.path)
        except FileNotFoundError:
            self.skipTest(f"{self.path} not present")
        self.review = _block(self.src, "function PlanReview(",
                             "\n}\n")

    def test_the_row_offers_the_button(self):
        self.assertIn('f.kind === "photo"', self.src)
        self.assertIn("Read as tax document", self.review)

    def test_the_arriving_plan_hands_no_photo_over(self):
        """What runs when the plan arrives — and anything else that runs
        without a press — never names a photo row."""
        arrived = _block(self.review, "bulkAnalyze(files)", "onError")
        self.assertNotIn("isPlanPhoto", arrived)
        self.assertNotIn("readPhoto", arrived)
        self.assertNotIn('"photo"', arrived)
        for effect in re.findall(r"useEffect\(\(\) => \{.*?\n  \}, \[",
                                 self.review, re.S):
            self.assertNotIn("readPhoto", effect)
            self.assertNotIn("onTaxDocs", effect)

    def test_only_the_press_hands_a_photo_to_the_tax_card(self):
        uses = [m.start() for m in re.finditer(r"readPhoto\(", self.review)]
        self.assertEqual(len(uses), 1, "one place reads a photo: the press")
        before = self.review[:uses[0]].rstrip()
        self.assertTrue(before.endswith(f"{self.press}={{() =>"),
                        "the photo is read from a press handler")
        # and the hand-off sends that one row's file, once
        body = _block(self.review, "const readPhoto = (i: number) => {",
                      "\n  };")
        self.assertIn("photosRead.includes(i)", body)
        self.assertIn("onTaxDocs([analysed[i]])", body)

    def test_a_row_acts_on_the_file_its_plan_was_analysed_from(self):
        """A plan left on screen while a later drop is analysed, or after
        that analysis fails, must not reach into the later drop's files by
        its own row numbers: the rows index the array the plan came from,
        and act only while that array is still the current drop."""
        arrived = _block(self.review, "bulkAnalyze(files)", "onError")
        self.assertIn("onSuccess: (p, files) =>", arrived)
        self.assertIn("setAnalysed(files)", arrived)
        self.assertIn("const current = analysed === files;", self.review)
        body = _block(self.review, "const readPhoto = (i: number) => {",
                      "\n  };")
        self.assertIn("!current", body)
        # nothing a row shows or presses reads the live drop by index
        rows = self.review[self.review.index("isPlanPhoto(f) && current"):]
        self.assertNotIn("files[f.index]", rows)
        self.assertIn("onRestore(analysed[f.index])", rows)
        self.assertRegex(rows, r"isRestoreRow\(f\) && onRestore && current")

    def test_a_replaced_or_failed_analysis_forgets_what_was_read(self):
        ok = _block(self.review, "onSuccess: (p, files) =>", "onError")
        self.assertIn("setPhotosRead([])", ok)
        failed = _block(self.review, "onError: (e, files) =>", "\n  });")
        self.assertIn("setPhotosRead([])", failed)

    def test_a_photo_cannot_be_ticked_into_the_import(self):
        self.assertRegex(self.review,
                         r'f\.kind === "unsupported" \|\| f\.oversized\s+'
                         r'\|\| isPlanPhoto\(f\)')


class WebReadsAPhotoOnlyOnThePress(ClientsReadAPhotoOnlyOnThePress,
                                   unittest.TestCase):
    path = "webapp/src/pages/Import.tsx"
    press = "onClick"


class PhoneReadsAPhotoOnlyOnThePress(ClientsReadAPhotoOnlyOnThePress,
                                     unittest.TestCase):
    path = "mobile/src/app/imports.tsx"
    press = "onPress"


class APhotoIsNeverRoutedByItsName(unittest.TestCase):
    """A camera file named "IMG_1040.JPG" is a photo, not a Form 1040:
    neither screen hands a photo to the tax card by its file name."""

    def test_both_screens_leave_photos_out_of_the_name_match(self):
        root = pathlib.Path(__file__).resolve().parents[2]
        for rel in ("webapp/src/pages/Import.tsx",
                    "mobile/src/app/imports.tsx"):
            src = (root / rel).read_text()
            self.assertIn("PHOTO_NAME_RE = /\\.(jpe?g|png|webp|gif|heic)$/i",
                          src, rel)
            self.assertRegex(
                src, r"isTaxDoc = \(f: \w+\) => !PHOTO_NAME_RE\.test\(f\.name\)",
                rel)


if __name__ == "__main__":
    unittest.main()
