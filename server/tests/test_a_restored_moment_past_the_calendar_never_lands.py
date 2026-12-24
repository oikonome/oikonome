"""A restored timestamp the database could not hand back never lands.

Postgres stores a moment whose UTC year is past 9999 (or before year 1),
and Python has no date for it, so every read of the row fails: the page
that lists it answers 500 for good, and the export that would carry the
household out fails too. A moment is held to the years the app reads a
date in, judged in UTC, wherever it stands in the archive."""

import datetime as dt
import unittest

from oikonome.sync import export, restore

from . import roundtrip_builders as rb
from .restore_invariants import fresh_household, read_member, rewrite_members

MOMENTS = ("9999-12-31T23:59:59-12:00", "0001-01-01T00:00:00+14:00",
           "9999-12-31T23:59:59", "0001-01-01 00:00:00",
           "2201-01-01T00:00:00+00:00", "1799-12-31T23:59:59+00:00")


class TheParserBoundsAMoment(unittest.TestCase):
    def test_a_moment_outside_the_years_the_app_reads_is_none(self):
        for m in MOMENTS:
            self.assertIsNone(restore._ts(m), m)

    def test_an_ordinary_moment_is_kept_as_it_was(self):
        for m in ("2026-03-04T05:06:07-08:00", "2026-03-04 05:06:07",
                  "1970-01-01T00:00:00+00:00"):
            self.assertEqual(restore._ts(m), dt.datetime.fromisoformat(m))

    def test_a_timestamp_column_refuses_one_in_any_form(self):
        for udt in ("timestamptz", "timestamp"):
            col = {"udt_name": udt}
            for m in MOMENTS:
                self.assertFalse(restore._takes(col, m), m)
                self.assertFalse(restore._takes(
                    col, dt.datetime.fromisoformat(m)), m)
            self.assertTrue(restore._takes(col, "2026-03-04 05:06:07"))
            self.assertTrue(restore._takes(col, "2026-03-04"))
            self.assertFalse(restore._takes(col, "9999-12-31"))


class TheHouseholdStillExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = fresh_household()
        try:
            rb.build(src, 1)
            cls.data = export.build_zip(src)
        finally:
            src.close()

    def test_every_moment_of_the_archive_replaced(self):
        import io
        import zipfile
        names = [n for n in zipfile.ZipFile(io.BytesIO(self.data)).namelist()
                 if n.endswith(".csv")]

        def edit_for(moment):
            def edit(recs):
                cols = [i for i, c in enumerate(recs[0])
                        if c == "at" or c.endswith("_at") or c == "as_of"]
                return [recs[0]] + [
                    [moment if i in cols else v for i, v in enumerate(r)]
                    for r in recs[1:]]
            return edit

        for moment in MOMENTS[:2]:
            with self.subTest(moment=moment):
                dest = fresh_household()
                try:
                    data = rewrite_members(self.data, {
                        n: edit_for(moment) for n in names
                        if read_member(self.data, n)})
                    restore.restore_zip(dest, data)
                    export.build_zip(dest)
                finally:
                    dest.close()


if __name__ == "__main__":
    unittest.main()
