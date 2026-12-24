"""Drawing a member's PDF for the vision model happens in a child process
with its own memory and CPU ceiling, the look at the page that comes before
the renderer included.

That look resolves references, and resolving one makes the PDF library
inflate the whole object stream the object sits in and keep it. No budget of
the walk sees those bytes, so a few hundred KB of upload could hold more
than a gigabyte in the process every household shares. Whatever a file does
must be paid by the child: the server's own peak stays where it was, and the
upload is refused."""

import os
import resource
import threading
import unittest
import zlib
from unittest import mock

from oikonome.engine import receipts
from oikonome.sync import pdf_sandbox

from .test_pdfimport import CHECKING_TEXT, make_pdf


def object_stream_pdf(streams: int, inflated: int = 3_990_000) -> bytes:
    """One page naming `streams` tiny resources, each alone in an object
    stream that inflates to `inflated` bytes from about 4 KB."""
    first = 10
    names = b" ".join(b"/X%d %d 0 R" % (i, first + 2 * i)
                      for i in range(streams))
    out = bytearray(b"%PDF-1.5\n")
    where: dict[int, tuple[int, int, int]] = {}

    def add(num: int, body: bytes) -> None:
        where[num] = (1, len(out), 0)
        out.extend(b"%d 0 obj\n%s\nendobj\n" % (num, body))
    add(1, b"<< /Type /Catalog /Pages 2 0 R >>")
    add(2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add(3, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
           b"/Contents 4 0 R /Resources << /ExtGState << %s >> >> >>" % names)
    add(4, b"<< /Length 0 >>\nstream\n\nendstream")
    for i in range(streams):
        num = first + 2 * i
        head = b"%d 0 " % num
        data = zlib.compress(head + b"<< /V 1 >>" + b" " * inflated, 9)
        add(num + 1, b"<< /Type /ObjStm /N 1 /First %d /Filter /FlateDecode "
                     b"/Length %d >>\nstream\n%s\nendstream"
            % (len(head), len(data), data))
        where[num] = (2, num + 1, 0)
    xref = first + 2 * streams
    start = len(out)
    where[xref] = (1, start, 0)
    rows = b"".join(
        bytes([kind]) + at.to_bytes(4, "big") + index.to_bytes(2, "big")
        for kind, at, index in (where.get(n, (0, 0, 0))
                                for n in range(xref + 1)))
    out.extend(b"%d 0 obj\n<< /Type /XRef /Size %d /W [1 4 2] /Root 1 0 R "
               b"/Length %d >>\nstream\n%s\nendstream\nendobj\nstartxref\n"
               b"%d\n%%%%EOF" % (xref, xref + 1, len(rows), rows, start))
    return bytes(out)


def _peak_rss_mb() -> float:
    # this process's own high-water mark, started afresh below
    with open("/proc/self/status") as f:
        return next(int(ln.split()[1]) / 1024 for ln in f
                    if ln.startswith("VmHWM:"))


def _reset_peak() -> None:
    with open("/proc/self/clear_refs", "w") as f:
        f.write("5")


class PdfPageDrawnInABoundedChildTests(unittest.TestCase):

    def setUp(self):
        self.assertFalse(pdf_sandbox.IN_PROCESS)

    def test_inflating_object_streams_cost_the_server_nothing(self):
        pdf = object_stream_pdf(100)
        self.assertLess(len(pdf), 450_000)
        _reset_peak()
        before = _peak_rss_mb()
        with self.assertRaises(receipts.ReceiptRefusal) as cm:
            receipts._pdf_first_page_png(pdf)
        self.assertLess(_peak_rss_mb() - before, 50.0)
        self.assertIn("this PDF's first page expands past the size limit",
                      str(cm.exception))
        self.assertIn("upload an image", str(cm.exception))

    def test_an_ordinary_page_with_object_streams_is_drawn(self):
        for pdf in (object_stream_pdf(3, 2_000), make_pdf(CHECKING_TEXT)):
            self.assertTrue(receipts._pdf_first_page_png(pdf)
                            .startswith(b"\x89PNG"))

    def test_a_drawing_child_past_its_cpu_allowance_is_refused(self):
        def limits(src, dst, mode):
            cmd = real(src, dst, mode)
            return [*cmd[:-1], "1"]
        real = pdf_sandbox._child_command
        used = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
        with mock.patch.object(pdf_sandbox, "_child_command", limits):
            with self.assertRaises(ValueError) as cm:
                receipts._pdf_first_page_png(object_stream_pdf(60))
        self.assertIn("size limit", str(cm.exception))
        self.assertLess(
            resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - used, 5)

    def test_a_pdf_that_gets_no_child_in_time_is_busy_not_broken(self):
        """Nothing is wrong with the file, so the receipt is recorded with
        the reason the sweep retries, never as a PDF to re-export."""
        full = threading.BoundedSemaphore(1)
        full.acquire()
        with mock.patch.object(pdf_sandbox, "_slots", full), \
                mock.patch.object(receipts, "_DECODE_WAIT_S", 0.1):
            with self.assertRaises(receipts.ReceiptRefusal) as cm:
                receipts._pdf_first_page_png(make_pdf(CHECKING_TEXT))
        self.assertEqual(str(cm.exception), receipts.BUSY_ERROR)

    def test_nothing_but_the_sandbox_opens_a_pdf(self):
        """A second door to either PDF library would run in the server."""
        root = os.path.dirname(os.path.dirname(pdf_sandbox.__file__))
        found = []
        for folder, _dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                if not name.endswith(".py") or path == pdf_sandbox.__file__:
                    continue
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                if "PdfReader(" in text or "pypdfium2 as" in text \
                        or "import pypdf" in text:
                    found.append(os.path.relpath(path, root))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
