"""An archive member the restore holds whole is bounded by what it would
cost in memory, not only by its bytes.

Most members are streamed a row at a time, so their row count costs
nothing. A few are read whole before the first row lands, because a row's
fate is decided over all of them (the owner movements, the rename journal,
the bills, the split parts, the stored documents). A row shorter than its
header is filled out to every column, so a member of one-character rows
under the widest header the restore takes is a few hundred bytes in the
ZIP and gigabytes once held, in the web process every household shares.
The settings member is read for its first row alone."""

import io
import tracemalloc
import unittest
import zipfile
from unittest import mock

from oikonome.sync import landers, restore

from .util import make_db, write_config

HELD = ("equity_movement.csv", "merchant_renames.csv", "bills.csv",
        "recurring.csv", "transaction_splits.csv", "income_documents.csv",
        "income_uploads.csv")
WIDE = ",".join(["id"] + [f"c{i}" for i in range(restore.MAX_COLUMNS - 1)])


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


class AWholeMemberIsBounded(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def peak(self, data: bytes, refused: bool) -> int:
        tracemalloc.start()
        try:
            if refused:
                with self.assertRaises(restore._ArchiveRefused) as e:
                    restore.restore_zip(self.conn, data)
                self.assertIn("too many rows", str(e.exception))
            else:
                restore.restore_zip(self.conn, data)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    def test_only_the_first_settings_row_is_held(self):
        data = _zip({"tenant_settings.csv":
                     WIDE + "\n" + "x\n" * 20_000,
                     "accounts.csv": "id,name\n"})
        self.assertLess(len(data), 4096)
        self.assertLess(self.peak(data, refused=False), 24 * 1024 * 1024)

    def test_a_member_held_whole_is_refused_past_its_room(self):
        with mock.patch.object(restore, "MAX_HELD_CELLS", 200_000):
            for name in HELD:
                with self.subTest(member=name):
                    data = _zip({name: WIDE + "\n" + "x\n" * 20_000,
                                 "accounts.csv": "id,name\n"})
                    self.assertLess(self.peak(data, refused=True),
                                    48 * 1024 * 1024)

    def test_the_room_is_far_above_a_real_household(self):
        """Fifty thousand owner movements, more than a century of daily
        ones, still fit under the export's own header."""
        columns = len(landers.LANDERS["equity_movement"].columns)
        self.assertGreater(restore.MAX_HELD_CELLS,
                           50_000 * (columns + 4 + restore._HELD_ROW_CELLS))

    def test_no_member_is_listed_whole_without_the_bound(self):
        """A lander that lists or sorts a member's rows asks for them
        through the bounded reader."""
        import inspect
        import re
        for mod in (landers, restore):
            src = inspect.getsource(mod)
            self.assertEqual(re.findall(
                r"(?:list|sorted|tuple)\(\s*\(?(?:r for r in )?"
                r"(?:R\.)?_rows\(", src), [], mod.__name__)


if __name__ == "__main__":
    unittest.main()
