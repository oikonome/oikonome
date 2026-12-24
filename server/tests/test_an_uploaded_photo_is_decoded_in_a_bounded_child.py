"""An uploaded photo is decoded in a child process with its own memory
ceiling, never in the server every household shares.

A pixel ceiling does not bound what decoding costs: a WebP of under a
hundred bytes that declares a canvas inside the ceiling makes its decoder
hold several whole copies of it, more than half a gigabyte. A receipt photo,
its clean-up at upload and a W-2 scan all take the same door."""

import io
import os
import threading
import unittest
from unittest import mock

from PIL import Image

from oikonome.engine import receipts, taxdocs
from oikonome.sync import pdf_sandbox

from .test_a_pdf_page_is_drawn_in_a_bounded_child import (_peak_rss_mb,
                                                          _reset_peak)


def _encoded(size, fmt: str, **kw) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (240, 240, 240)).save(buf, format=fmt, **kw)
    return buf.getvalue()


class PhotoDecodedInABoundedChildTests(unittest.TestCase):

    def setUp(self):
        self.assertFalse(pdf_sandbox.IN_PROCESS)

    def _peak_growth(self, fn):
        _reset_peak()
        before = _peak_rss_mb()
        out = fn()
        return _peak_rss_mb() - before, out

    def test_a_tiny_file_with_a_huge_canvas_costs_the_server_nothing(self):
        bomb = _encoded((7_300, 5_400), "WEBP", lossless=True, method=0)
        self.assertLess(len(bomb), 1_000)
        self.assertLess(7_300 * 5_400, receipts.MAX_DECODE_PX)

        def receipt():
            with self.assertRaises(receipts.ReceiptRefusal) as cm:
                receipts._shrink_image(bomb, "image/webp")
            return str(cm.exception)
        spent, said = self._peak_growth(receipt)
        self.assertLess(spent, 60.0)
        self.assertIn("up to 16 megapixels", said)

        def w2():
            with self.assertRaises(ValueError) as cm:
                taxdocs._w2_image(bomb, "image/webp")
            return str(cm.exception)
        spent, said = self._peak_growth(w2)
        self.assertLess(spent, 60.0)
        self.assertIn("too large to read", said)
        self.assertIn("up to 16 megapixels", said)

    def test_the_size_the_refusal_names_fits_in_every_format(self):
        """And a larger one is shrunk or refused for its size: never sent to
        the model whole, never called unreadable."""
        ways = {"png": ("PNG", {"compress_level": 1}),
                "webp": ("WEBP", {"quality": 60}),
                "lossless webp": ("WEBP", {"lossless": True, "method": 0})}
        for name, (fmt, kw) in ways.items():
            for size, sure in (((4_000, 4_000), True), ((5_100, 6_600), False),
                               ((7_300, 5_400), False),
                               ((8_064, 6_048), False)):
                with self.subTest(format=name, size=size):
                    buf = io.BytesIO()
                    Image.new("RGBA", size, (240, 240, 240, 255)).save(
                        buf, format=fmt, **kw)
                    try:
                        out, mime = receipts._shrink_image(
                            buf.getvalue(), "image/" + fmt.lower())
                    except receipts.ReceiptRefusal as e:
                        self.assertFalse(sure, str(e))
                        self.assertIn("too large", str(e))
                        continue
                    self.assertEqual(mime, "image/jpeg")
                    self.assertEqual(max(Image.open(io.BytesIO(out)).size),
                                     receipts.MAX_VISION_PX)

    def test_a_webp_says_its_size_however_it_is_packed(self):
        for kw in ({"quality": 60}, {"lossless": True}):
            for mode in ("RGB", "RGBA"):
                buf = io.BytesIO()
                Image.new(mode, (301, 207)).save(buf, format="WEBP", **kw)
                self.assertEqual(pdf_sandbox._webp_pixels(buf.getvalue()),
                                 301 * 207, (kw, mode))
        self.assertEqual(pdf_sandbox._webp_pixels(_encoded((9, 9), "PNG")), 0)

    def test_a_phones_largest_photo_is_scaled(self):
        photo = _encoded((8_160, 6_120), "JPEG", quality=60)
        out, _ = receipts._shrink_image(photo, "image/jpeg")
        self.assertEqual(max(Image.open(io.BytesIO(out)).size),
                         receipts.MAX_VISION_PX)

    def test_cleaning_up_a_photo_decodes_it_in_the_child(self):
        photo = _encoded((3_400, 3_400), "WEBP", lossless=True, method=0)
        spent, out = self._peak_growth(
            lambda: receipts._optimize(photo, "image/webp"))
        self.assertIsNotNone(out)
        # the clean-up itself works on a bounded bitmap; decoding this one
        # at full size takes about 240 MB
        self.assertLess(spent, 150.0)

    def test_a_phone_photo_is_scaled_and_a_small_one_goes_as_it_is(self):
        photo = _encoded((4_000, 3_000), "JPEG")
        out, mime = receipts._shrink_image(photo, "image/jpeg")
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(max(Image.open(io.BytesIO(out)).size),
                         receipts.MAX_VISION_PX)
        small = _encoded((300, 200), "PNG")
        self.assertEqual(receipts._shrink_image(small, "image/png"),
                         (small, "image/png"))

    def test_a_sideways_photo_is_cleaned_up_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6                  # turned a quarter
        photo = _encoded((900, 600), "JPEG", exif=exif)
        out, _ = receipts._optimize(photo, "image/jpeg")
        w, h = Image.open(io.BytesIO(out)).size
        self.assertGreater(h, w)

    def test_a_photo_that_gets_no_child_in_time_is_busy_not_broken(self):
        full = threading.BoundedSemaphore(1)
        full.acquire()
        photo = _encoded((2_000, 1_000), "JPEG")
        with mock.patch.object(pdf_sandbox, "_slots", full), \
                mock.patch.object(pdf_sandbox, "EXTRACT_SECONDS", 0.1), \
                mock.patch.object(pdf_sandbox, "CHILD_GRACE_SECONDS", 0.1), \
                mock.patch.object(receipts, "_DECODE_WAIT_S", 0.1), \
                mock.patch.object(receipts, "_OPTIMIZE_WAIT_S", 0.1):
            with self.assertRaises(receipts.ReceiptRefusal) as cm:
                receipts._shrink_image(photo, "image/jpeg")
            self.assertEqual(str(cm.exception), receipts.BUSY_ERROR)
            with mock.patch.object(pdf_sandbox, "scaled_image",
                                   wraps=pdf_sandbox.scaled_image) as decode, \
                    self.assertRaises(ValueError) as cm:
                taxdocs._w2_image(photo, "image/jpeg")
            self.assertEqual(str(cm.exception), taxdocs.BUSY_ERROR)
            # the operator's own wait, as for a receipt
            self.assertEqual(decode.call_args.kwargs["wait"], 0.1)
            # an upload is never held up: it keeps the original alone
            self.assertIsNone(receipts._optimize(photo, "image/jpeg"))

    def test_nothing_but_the_sandbox_opens_an_uploaded_image(self):
        root = os.path.dirname(os.path.dirname(pdf_sandbox.__file__))
        found = []
        for folder, _dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                if not name.endswith(".py") or path == pdf_sandbox.__file__:
                    continue
                with open(path, encoding="utf-8") as f:
                    if "Image.open(" in f.read():
                        found.append(os.path.relpath(path, root))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
