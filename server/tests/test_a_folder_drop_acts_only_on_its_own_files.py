"""A drop on the Import page acts only on its own files.

What breaks if these fail: a folder dropped, then replaced by another
before the first one's plan came back, let the first plan's late answer
take the screen, clear the second drop's pressed rows, or hand the first
folder's files to the tax reader; a folder full of photos sent every
picture's bytes to the plan door and ran past its batch cap; and a tax PDF
whose name carries no tax word ("scan.pdf") could never reach the tax
reader at all.

Both apps keep a drop as one object (its files, its plan, its presses) in
a pure module — webapp/src/lib/importDrop.ts and its phone twin
mobile/src/lib/importDrop.ts — and these tests drive that module under
node, so they protect behaviour, not source text.
"""

import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
WEB = ROOT / "webapp" / "src" / "lib" / "importDrop.ts"
PHONE = ROOT / "mobile" / "src" / "lib" / "importDrop.ts"

# A file is {name, bytes}; the plan door's answer is invented, shaped as
# the server's rows are (index into the files sent, kind, action).
RUNNER = r"""
import assert from "node:assert/strict";
const m = await import(%(helper)s);
const f = (name) => ({ name });
const byName = (n) => /w-?2|1040/i.test(n.name);
const row = (index, name, kind, action = "import") =>
  ({ index, name, kind, action, account_id: null });

const checks = {
  a_folder_of_photos_uploads_no_photo_bytes_to_the_plan() {
    const files = [f("IMG_0001.jpg"), f("beach.PNG"), f("receipt.heic"),
                   f("bank.csv"), f("w2_2023.pdf")];
    const d = m.routeDrop(1, files, byName);
    assert.deepEqual(d.uploaded.map((x) => x.name), ["bank.csv"]);
    assert.deepEqual(d.photos.map((x) => x.name),
                     ["IMG_0001.jpg", "beach.PNG", "receipt.heic"]);
    assert.deepEqual(d.nameTax.map((x) => x.name), ["w2_2023.pdf"]);
    assert.deepEqual(m.startDrop(d).analyze.map((x) => x.name), ["bank.csv"]);
    // photos alone: nothing goes to the plan door at all, and the rows
    // are drawn from the drop itself
    const only = m.routeDrop(2, [f("a.jpg"), f("b.jpeg")], byName);
    const s = m.startDrop(only);
    assert.equal(s.analyze, null);
    assert.equal(s.planned.dropId, 2);
    assert.equal(s.planned.plan, null);
    assert.deepEqual(m.photoRows(only).map((r) => [r.key, r.name, r.kind]),
                     [["p0", "a.jpg", "photo"], ["p1", "b.jpeg", "photo"]]);
  },

  a_late_failure_of_an_older_drop_leaves_the_newer_drops_presses() {
    const old = m.routeDrop(1, [f("a.csv")], byName);
    const now = m.routeDrop(2, [f("b.csv"), f("w.jpg")], byName);
    let p = m.startDrop(now).planned;
    p = m.analyzeSucceeded(p, 2, now, { token: "t2", files: [row(0, "b.csv", "CSV")] });
    const r = m.pressRead(p, 2, 2, now, "p0");
    assert.equal(r.file.name, "w.jpg");
    p = r.planned;
    assert.equal(m.analyzeFailed(old, 2), false, "an older drop's failure is not said");
    // nothing about the newer drop moved
    assert.ok(p.read.has("p0"));
    assert.equal(p.plan.token, "t2");
    // and the current drop's own failure is
    assert.equal(m.analyzeFailed(now, 2), true);
  },

  a_late_success_of_an_older_drop_neither_replaces_the_plan_nor_hands_files_on() {
    const old = m.routeDrop(1, [f("a.csv"), f("scan.pdf")], byName);
    const now = m.routeDrop(2, [f("b.csv")], byName);
    let p = m.startDrop(now).planned;
    p = m.analyzeSucceeded(p, 2, now, { token: "t2", files: [row(0, "b.csv", "CSV")] });
    const late = m.analyzeSucceeded(p, 2, old,
      { token: "t1", files: [row(0, "a.csv", "CSV"),
                             row(1, "scan.pdf", "tax document")] });
    assert.equal(late, p, "the older answer changes nothing");
    assert.equal(late.plan.token, "t2");
    // and an answer carrying the kind older servers never send is not a
    // hand-off: the module has no such path
    assert.equal(m.handOffOnArrival, undefined);
  },

  a_tax_pdf_named_scan_can_be_sent_to_the_tax_reader_and_is_not_also_imported() {
    const d = m.routeDrop(3, [f("bank.csv"), f("scan.pdf")], byName);
    assert.deepEqual(d.uploaded.map((x) => x.name), ["bank.csv", "scan.pdf"]);
    let p = m.startDrop(d).planned;
    p = m.analyzeSucceeded(p, 3, d, { token: "t3",
      files: [row(0, "bank.csv", "CSV"), row(1, "scan.pdf", "PDF statement")] });
    assert.ok(m.readable(p.plan.files[1]), "every PDF row offers the reader");
    assert.ok(!m.readable(p.plan.files[0]));
    const r = m.pressRead(p, 3, 3, d, "f1");
    assert.equal(r.file, d.uploaded[1]);
    p = r.planned;
    assert.equal(p.plan.files[1].action, "skip");
    const cap = m.runCapture(p, 3, d);
    assert.deepEqual(cap.files.filter((x) => x.action === "import")
                        .map((x) => x.name), ["bank.csv"]);
    // one press is one read
    assert.equal(m.pressRead(p, 3, 3, d, "f1").file, null);
    // a ticked-back row would import it after all: the tick is refused
    assert.equal(m.patchRow(p, 3, 1, { action: "import" }), p);
  },

  a_row_read_while_its_import_is_being_sent_is_not_handed_on() {
    const d = m.routeDrop(1, [f("scan.pdf"), f("w.jpg")], byName);
    let p = m.startDrop(d).planned;
    p = m.analyzeSucceeded(p, 1, d, { token: "t1",
      files: [row(0, "scan.pdf", "PDF statement")] });
    const c = m.runCapture(p, 1, d);
    assert.equal(c.files[0].action, "import");
    p = m.runStarted(p, c);
    // the server froze the plan with the row as an import: reading it now
    // would import it AND read it, so neither a read nor a tick lands
    for (const key of ["f0", "p0"]) {
      const r = m.pressRead(p, 1, 1, d, key);
      assert.equal(r.file, null, key);
      assert.equal(r.planned, p, key);
    }
    assert.equal(m.patchRow(p, 1, 0, { action: "skip" }), p);
    assert.equal(m.runCapture(p, 1, d), null);
    // refused: the rows can be changed again
    p = m.runFailed(p, c);
    assert.equal(m.pressRead(p, 1, 1, d, "f0").file.name, "scan.pdf");
  },

  a_press_on_a_replaced_drops_row_reads_nothing() {
    const old = m.routeDrop(1, [f("scan.pdf"), f("w.jpg")], byName);
    let p = m.startDrop(old).planned;
    p = m.analyzeSucceeded(p, 1, old, { token: "t1",
      files: [row(0, "scan.pdf", "PDF statement")] });
    // a newer drop is the latest now; the old rows are still on screen
    for (const key of ["f0", "p0"]) {
      const r = m.pressRead(p, 2, 1, old, key);
      assert.equal(r.file, null, key);
      assert.equal(r.planned, p, key);
    }
    // a run pressed on it sends nothing, and the old drop's run answer
    // does not clear a newer plan
    assert.equal(m.runCapture(p, 2, old), null);
    const now = m.routeDrop(2, [f("b.csv")], byName);
    let q = m.startDrop(now).planned;
    q = m.analyzeSucceeded(q, 2, now, { token: "t2", files: [row(0, "b.csv", "CSV")] });
    assert.equal(m.runSettled(q, { dropId: 1 }), q);
    assert.equal(m.runSettled(q, { dropId: 2 }), null);
  },

  an_archive_beside_a_photo_stays_in_the_plan() {
    const d = m.routeDrop(4, [f("export.zip"), f("w.jpg")], byName);
    const plan = { token: "t", restore_door: "/x",
                   files: [row(0, "export.zip", "Oikonome export ZIP")] };
    assert.equal(m.restoreAlone(d, plan, () => true), null);
    const alone = m.routeDrop(5, [f("export.zip")], byName);
    assert.equal(m.restoreAlone(alone, plan, () => false), alone.uploaded[0]);
  },

  hand_off_ids_never_repeat() {
    const a = m.handOffs([f("x.pdf"), f("x.pdf")]);
    const b = m.handOffs([f("x.pdf")]);
    const ids = [...a, ...b].map((h) => h.id);
    assert.equal(new Set(ids).size, 3);
  },
};
const only = %(only)s;
await checks[only]();
"""


class _DropTests:
    helper: pathlib.Path

    def _run(self, name):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        self.assertTrue(self.helper.exists(), f"{self.helper} is missing")
        src = RUNNER % {"helper": json.dumps(self.helper.as_uri()),
                        "only": json.dumps(name)}
        r = subprocess.run(
            [node, "--experimental-strip-types", "--no-warnings",
             "--input-type=module", "-e", src],
            capture_output=True, text=True, timeout=120)
        if r.returncode != 0 and "bad option" in (r.stderr or ""):
            self.skipTest("node too old for --experimental-strip-types")
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_a_folder_of_photos_uploads_no_photo_bytes_to_the_plan(self):
        self._run("a_folder_of_photos_uploads_no_photo_bytes_to_the_plan")

    def test_a_late_failure_of_an_older_drop_leaves_the_newer_drops_presses(self):
        self._run("a_late_failure_of_an_older_drop_leaves_the_newer_drops_presses")

    def test_a_late_success_of_an_older_drop_neither_replaces_the_plan_nor_hands_files_on(self):
        self._run("a_late_success_of_an_older_drop_neither_replaces_the_plan_nor_hands_files_on")

    def test_a_tax_pdf_named_scan_can_be_sent_to_the_tax_reader_and_is_not_also_imported(self):
        self._run("a_tax_pdf_named_scan_can_be_sent_to_the_tax_reader_and_is_not_also_imported")

    def test_a_row_read_while_its_import_is_being_sent_is_not_handed_on(self):
        self._run("a_row_read_while_its_import_is_being_sent_is_not_handed_on")

    def test_a_press_on_a_replaced_drops_row_reads_nothing(self):
        self._run("a_press_on_a_replaced_drops_row_reads_nothing")

    def test_an_archive_beside_a_photo_stays_in_the_plan(self):
        self._run("an_archive_beside_a_photo_stays_in_the_plan")

    def test_hand_off_ids_never_repeat(self):
        self._run("hand_off_ids_never_repeat")


class WebDrop(_DropTests, unittest.TestCase):
    helper = WEB


class PhoneDrop(_DropTests, unittest.TestCase):
    helper = PHONE


class TheTwinsAreOneModule(unittest.TestCase):
    """The phone's copy is the web's: one rule, two bundles."""

    def test_the_phone_copy_matches_the_web(self):
        if not WEB.exists() or not PHONE.exists():
            self.skipTest("a twin is missing")
        self.assertEqual(WEB.read_text(), PHONE.read_text())


class ScreensUseTheDrop(unittest.TestCase):
    """Neither screen keeps the old index-into-the-live-drop state, nor the
    hand-off of a "tax document" kind no server sends."""

    def test_both_screens(self):
        for rel in ("webapp/src/pages/Import.tsx",
                    "mobile/src/app/imports.tsx"):
            src = (ROOT / rel).read_text()
            self.assertIn("importDrop", src, rel)
            self.assertNotIn('"tax document"', src, rel)
            self.assertNotIn("photosRead", src, rel)


if __name__ == "__main__":
    unittest.main()
