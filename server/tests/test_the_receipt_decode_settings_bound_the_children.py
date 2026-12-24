"""The documented receipt decode settings are the limits a photo meets.

A photo and a PDF page are decoded in child processes, and those are counted
in one place. An operator who raises how many decodes may run, or how long a
read waits for one, gets that: a fixed number of children, or a fixed wait
for one, behind the settings would leave them saying what is not so.
"""
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from oikonome.engine import receipts
from oikonome.sync import pdf_sandbox

_PEAK = """
import threading, time
from oikonome.engine import receipts
from oikonome.sync import pdf_sandbox
now, peak, lock = [0], [0], threading.Lock()
def child(src, dst, mode, tmp, wait, too_big):
    with lock:
        now[0] += 1
        peak[0] = max(peak[0], now[0])
    time.sleep(0.4)
    with lock:
        now[0] -= 1
    with open(dst, "wb") as f:
        f.write(b"K")
pdf_sandbox._wait_for_child = child
def read():
    with receipts._DECODE_GATE:
        receipts._shrink_image(b"photo", "image/jpeg")
ts = [threading.Thread(target=read) for _ in range(8)]
[t.start() for t in ts]
[t.join() for t in ts]
print("peak", peak[0], "children", pdf_sandbox.CHILD_SLOTS)
"""


def _peak(**settings) -> str:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("OIKONOME_RECEIPT_")}
    out = subprocess.run(
        [sys.executable, "-c", _PEAK], env={**env, **settings},
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True, text=True, timeout=120)
    return out.stdout.strip() or out.stderr[-800:]


class TheReceiptDecodeSettingsBoundTheChildren(unittest.TestCase):
    def test_raising_the_reads_raises_the_decodes_that_run(self):
        self.assertEqual(_peak(OIKONOME_RECEIPT_PARSE_CONCURRENCY="6"),
                         "peak 6 children 6")

    def test_the_defaults_leave_room_for_every_clean_up_they_name(self):
        self.assertEqual(_peak(), "peak 2 children 3")

    def test_lowering_the_settings_never_starves_a_pdf_statement(self):
        self.assertEqual(_peak(OIKONOME_RECEIPT_PARSE_CONCURRENCY="1",
                               OIKONOME_RECEIPT_OPTIMIZE_CONCURRENCY="1"),
                         "peak 1 children 2")

    def test_a_read_waits_for_a_child_as_long_as_the_setting_says(self):
        """Not the PDF extraction's own wait, which is another limit."""
        full = threading.BoundedSemaphore(1)
        full.acquire()
        for read in (lambda: receipts._shrink_image(b"photo", "image/jpeg"),
                     lambda: receipts._pdf_first_page_png(b"%PDF-1.4")):
            began = time.monotonic()
            with mock.patch.object(pdf_sandbox, "_slots", full), \
                    mock.patch.object(pdf_sandbox, "EXTRACT_SECONDS", 3), \
                    mock.patch.object(pdf_sandbox, "CHILD_GRACE_SECONDS", 0), \
                    mock.patch.object(receipts, "_DECODE_WAIT_S", 0.2), \
                    self.assertRaises(receipts.ReceiptRefusal) as cm:
                read()
            self.assertEqual(str(cm.exception), receipts.BUSY_ERROR)
            self.assertLess(time.monotonic() - began, 2)


if __name__ == "__main__":
    unittest.main()
