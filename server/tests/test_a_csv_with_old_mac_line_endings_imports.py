"""A CSV whose records end in a bare carriage return imports like any other.

Excel for Mac's "CSV (Macintosh)" format and older bank and desktop-finance
exports end each record with a lone CR. Split only on LF, the whole file is
one line: a short one fails inside the csv module with no sentence for the
person, a long one is refused as "not a column header". The upload is read
where its bytes become text with those record ends as LF, so every CSV door
sees the records the file holds. Only a file with no LF is read this way,
and a field's own bytes are never touched: they are what a file row's id is
computed from, so a file an earlier build imported must re-import onto the
same rows.
"""

import unittest

from oikonome.sync import csvimport
from oikonome.web import bulk_import, pages

from .util import make_db, write_config

MAPPING = {"date": "Date", "amount": "Amount", "name": "Description"}


def _file(n: int, eol: str) -> bytes:
    rows = ["Date,Description,Amount"] + [
        f"2026-03-{1 + i % 28:02d},LANTERN BAKERY {i},-{3 + i % 7}.25"
        for i in range(n)]
    return (eol.join(rows) + eol).encode()


class CsvWithOldMacLineEndingsImports(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _imported(self, data: bytes) -> int:
        text = pages.upload_text(data)
        self.assertEqual(csvimport.read_header(text),
                         ["Date", "Description", "Amount"])
        return csvimport.import_csv(self.conn, "chk", text,
                                    MAPPING)["imported"]

    def test_a_short_cr_only_file_imports_every_row(self):
        self.assertEqual(self._imported(_file(3, "\r")), 3)

    def test_a_long_cr_only_file_is_not_taken_for_one_header_line(self):
        data = _file(4000, "\r")
        self.assertGreater(len(data), csvimport.MAX_HEADER_CHARS)
        self.assertEqual(self._imported(data), 4000)

    def test_crlf_and_lf_files_read_as_before(self):
        self.assertEqual(self._imported(_file(3, "\r\n")), 3)
        self.assertEqual(self._imported(_file(3, "\n")), 0)   # same rows

    def test_a_cr_inside_a_quoted_field_stays_in_the_field(self):
        text = pages.upload_text(
            b'Date,Description,Amount\r2026-03-02,"LANTERN\rBAKERY",-4.25\r')
        rows = list(csvimport.bounded_dict_reader(text))
        self.assertEqual(rows[0]["Description"], "LANTERN\rBAKERY")

    def test_a_header_the_csv_reader_refuses_is_refused_in_a_sentence(self):
        with self.assertRaisesRegex(ValueError, "not a CSV header row"):
            csvimport.read_header("Date,Amount\rx,1\n")

    def test_the_bulk_sniff_reads_the_amounts_of_a_cr_only_file(self):
        self.assertEqual(bulk_import._csv_sign_guess(_file(40, "\r")),
                         ("bank", True))


class AFileAnEarlierBuildImportedReimportsOntoItsRows(unittest.TestCase):
    """A CRLF or LF file with a line break inside a quoted field reaches
    the importer as an earlier build read it: decoded, nothing else."""

    MAPPING = {"date": "Date", "name": "Description", "amount": "Amount"}

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _rows(self):
        return [r["name"] for r in self.conn.execute(
            "SELECT name FROM transactions WHERE account_id='chk' "
            "AND removed=0 ORDER BY name").fetchall()]

    def test_a_quoted_crlf_reimports_as_a_match_not_a_second_row(self):
        data = (b'Date,Description,Amount\r\n01/02/2026,"BIRCH TOOLS\r\n'
                b'REF 4410",-12.50\r\n01/03/2026,Plain Store,-1.00\r\n')
        # the reading every earlier build gave the bytes
        before = data.decode("utf-8-sig")
        csvimport.import_csv(self.conn, "chk", before, self.MAPPING)
        r = csvimport.import_csv(self.conn, "chk", pages.upload_text(data),
                                 self.MAPPING)
        self.assertEqual(r["imported"], 0)
        self.assertEqual(self._rows(), ["BIRCH TOOLS\r\nREF 4410",
                                        "Plain Store"])

    def test_crlf_and_lf_files_reach_the_importer_byte_for_byte(self):
        for data in (b'Date,Description,Amount\r\n01/02/2026,"A\r\nB",-1\r\n',
                     b'Date,Description,Amount\n01/02/2026,"A\rB",-1\n'):
            with self.subTest(data=data):
                self.assertEqual(pages.upload_text(data),
                                 data.decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
