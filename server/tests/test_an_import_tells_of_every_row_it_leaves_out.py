"""An import takes every charge a file holds, or says how many it could not.

A row with an amount and no description is a charge like any other and is
named as the OFX and QIF importers name one. A row without a date or an
amount cannot be stored, and the result counts it. Which way the money went
is read from a column that names a direction and answers for every row,
when the amounts carry no sign; any other column decides nothing. A file in
another currency is imported as it stands and says so on every upload; one
that mixes currencies names the rows in the other one.
"""
import unittest

from oikonome.sync import (competitors, csvimport, mintimport, ofximport,
                           qifimport, ynabimport)
from oikonome.web.pages import dispatch_import

from .util import make_db, write_config

MAPPING = {"date": "Date", "amount": "Amount", "name": "Description"}
ONE = ["1 row was left out: no date or no amount"]


class _Ledger(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.conn.execute("DELETE FROM transactions")

    def rows(self):
        return [(r["name"], float(r["amount"])) for r in self.conn.execute(
            "SELECT name, amount FROM transactions WHERE removed = 0"
            " ORDER BY date, id").fetchall()]


class LeftOutRowsTests(_Ledger):
    def test_a_csv_row_without_a_description_is_imported(self):
        r = csvimport.import_csv(
            self.conn, "chk", "Date,Description,Amount\n"
            "2026-06-01,,-55.00\n2026-06-02,KAYAK HIRE,-20.00\n", MAPPING)
        self.assertEqual((r["imported"], r["warnings"]), (2, []))
        self.assertEqual(self.rows(), [("?", 55.0), ("KAYAK HIRE", 20.0)])

    def test_a_csv_row_without_a_description_takes_its_merchant(self):
        csvimport.import_csv(
            self.conn, "chk", "Date,Description,Amount,Merchant\n"
            "2026-06-01, ,-55.00,Kayak Hire\n",
            {**MAPPING, "merchant": "Merchant"})
        self.assertEqual(self.rows(), [("Kayak Hire", 55.0)])

    def test_csv_rows_without_a_date_or_an_amount_are_counted(self):
        r = csvimport.import_csv(
            self.conn, "chk", "Date,Description,Amount\n"
            "2026-06-01,KAYAK HIRE,-20.00\n,Pending,-3.00\n"
            "2026-06-02,Note,\n , , \n,,\n", MAPPING)
        self.assertEqual(r["imported"], 1)
        self.assertEqual(r["warnings"],
                         ["2 rows were left out: no date or no amount"])

    def test_debit_and_credit_columns_count_the_row_with_neither(self):
        r = csvimport.import_csv(
            self.conn, "chk", "Date,Description,Debit,Credit\n"
            "2026-06-01,KAYAK HIRE,20.00, \n2026-06-02,Note,,\n",
            {"date": "Date", "name": "Description", "debit": "Debit",
             "credit": "Credit"})
        self.assertEqual((r["imported"], r["warnings"]), (1, ONE))

    def test_the_other_apps_exports_count_them_too(self):
        monarch = ("Date,Merchant,Category,Account,Original Statement,Amount\n"
                   "2026-06-01,Kayak Hire,Fun,A,,-20.00\n"
                   "2026-06-02,Note,Fun,A,NOTE,\n")
        copilot = ("date,name,amount,status,category,account\n"
                   "2026-06-01,Kayak Hire,20.00,posted,Fun,A\n"
                   "2026-06-02,Note,,posted,Fun,A\n")
        mint = ("Date,Description,Original Description,Amount,"
                "Transaction Type,Category,Account Name\n"
                "6/01/2026,Kayak Hire, ,20.00,debit,Fun,A\n"
                "6/02/2026,Note,NOTE,,debit,Fun,A\n")
        qif = ("!Type:Bank\nD06/01/2026\nT-20.00\nPKayak Hire\n^\n"
               "D06/02/2026\nPNote\n^\n")
        ynab = ("Account,Flag,Date,Payee,Memo,Outflow,Inflow\n"
                "A,,06/01/2026,Kayak Hire,,$20.00,$0.00\n"
                "A,,06/02/2026,Zero,,$0.00,$0.00\n"
                "A,,,Kayak Hire,,$5.00,$0.00\n")
        for door, text in ((competitors.import_monarch, monarch),
                           (competitors.import_copilot, copilot),
                           (mintimport.import_mint, mint),
                           (qifimport.import_qif, qif),
                           (ynabimport.import_ynab, ynab)):
            with self.subTest(door=door.__name__):
                self.conn.execute("DELETE FROM transactions")
                r = door(self.conn, "chk", text)
                self.assertEqual((r["imported"], r["warnings"]), (1, ONE))
                self.assertEqual(self.rows(), [("Kayak Hire", 20.0)])

    def test_a_mint_row_that_does_not_say_which_way_is_not_guessed(self):
        r = mintimport.import_mint(
            self.conn, "chk", "Date,Description,Original Description,Amount,"
            "Transaction Type,Category,Account Name\n"
            "6/01/2026,Kayak Hire,KAYAK,20.00, Debit,Fun,A\n"
            "6/02/2026,Pay,PAY,90.00,credit,Fun,A\n"
            "6/03/2026,Canoe,CANOE,7.00,,Fun,A\n")
        self.assertEqual(self.rows(), [("KAYAK", 20.0), ("PAY", -90.0)])
        self.assertEqual(r["warnings"], [
            "1 row was left out: the Transaction Type does not say debit or "
            "credit"])


class DirectionColumnTests(_Ledger):
    HEAD = "Date,Description,Amount,Type\n"

    def door(self, text, sign="bank"):
        return dispatch_import(self.conn, "chk", sign, "a.csv",
                                         text.encode())

    def test_unsigned_amounts_take_the_direction_the_file_gives(self):
        for debit, credit in (("DEBIT", "CREDIT"), ("Dr", "Cr")):
            for sign in ("bank", "plaid"):
                with self.subTest(debit=debit, sign=sign):
                    self.conn.execute("DELETE FROM transactions")
                    r, ask = self.door(
                        self.HEAD + f"2026-06-01,KAYAK HIRE,20.00,{debit}\n"
                        f"2026-06-02,PAYROLL,900.00,{credit}\n", sign)
                    self.assertIsNone(ask)
                    self.assertEqual(self.rows(), [("KAYAK HIRE", 20.0),
                                                   ("PAYROLL", -900.0)])

    def test_signed_amounts_are_read_as_they_stand(self):
        self.door(self.HEAD + "2026-06-01,KAYAK HIRE,-20.00,DEBIT\n"
                  "2026-06-02,REVERSAL,5.00,DEBIT\n")
        self.assertEqual(self.rows(),
                         [("KAYAK HIRE", 20.0), ("REVERSAL", -5.0)])

    # (header, the values of three rows whose amounts are all positive, the
    # rows that are money out by that column; None: the column says nothing
    # and the file's sign convention stands, as it does without the column)
    SHAPES = [
        ("Transaction Type", "Debit Credit Debit", "101"),
        ("Transaction Type", "DEBIT DEBIT DEBIT", "111"),
        ("Transaction Type", "Credit Credit Credit", None),
        ("Transaction Type", "Purchase Payment Fee", None),
        ("Transaction Type", "Debit_Card_Purchase Fee Credit", None),
        ("Transaction Type", "Debit - Credit", None),
        ("Trans. Type", "debit credit credit", "100"),
        ("Debit/Credit", "D C D", "101"),
        ("Debit/Credit", "D D D", "111"),
        ("Credit or Debit", "Credit Debit Credit", "010"),
        ("DR/CR", "DR CR DR", "101"),
        ("Dr/Cr", "DR CR -", None),
        ("CR/DR", "Cr Cr Cr", None),
        ("Credit Debit Indicator", "DBIT CRDT DBIT", "101"),
        ("Credit_Debit_Indicator", "Debit Debit Debit", "111"),
        ("Credit Debit Indicator", "CRDT CRDT DBIT", "001"),
        ("Type", "Debit Credit Debit", "101"),
        ("Type", "DR CR CR", "100"),
        ("Type", "Debit Debit Debit", None),
        ("Type", "Credit Credit Credit", None),
        ("Type", "ACH Debit Credit", None),
        ("Type", "Sale Return Payment", None),
        ("Type", "Debit_Card_Purchase Fee Deposit", None),
        ("Type", "C C C", None),
        ("Status", "C C C", None),
        ("Status", "C D C", None),
        ("Status", "Posted Posted Pending", None),
        ("Account Type", "Credit Credit Credit", None),
        ("Account Type", "Debit Credit Debit", None),
        ("Card Type", "Debit Debit Credit", None),
        ("Card", "Credit Debit Credit", None),
        ("Payment Method", "Credit Debit Credit", None),
        ("Payment Type", "Debit Debit Debit", None),
        ("Payment Type", "Credit Debit Cash", None),
        ("Method", "Debit Credit Debit", None),
        ("Class", "C D C", None),
        ("Code", "D C D", None),
        ("Grade", "D D C", None),
        ("Memo", "DEBIT CREDIT DEBIT", None),
        ("Notes", "- - Debit", None),
        ("Credit Card", "Credit Credit Credit", None),
        ("Tag", "debit - credit", None),
    ]

    def test_only_a_column_that_names_a_direction_decides_it(self):
        for sign, plain in (("bank", -1), ("plaid", 1)):
            for header, values, out in self.SHAPES:
                with self.subTest(sign=sign, header=header, values=values):
                    self.conn.execute("DELETE FROM transactions")
                    cells = [v.replace("_", " ").replace("-", "")
                             if v != "-" else "" for v in values.split()]
                    r, ask = self.door(
                        f"Date,Description,Amount,{header}\n" + "".join(
                            f"2026-06-0{n},SHOP {n},{n}0.00,{v}\n"
                            for n, v in enumerate(cells, 1)), sign)
                    self.assertIsNone(ask)
                    ways = ([plain] * 3 if out is None else
                            [1 if c == "1" else -1 for c in out])
                    self.assertEqual(
                        self.rows(), [(f"SHOP {n}", w * n * 10.0)
                                      for n, w in enumerate(ways, 1)])

    def test_importing_the_file_again_corrects_rows_stored_one_way(self):
        text = (self.HEAD + "2026-06-01,KAYAK HIRE,20.00,DEBIT\n"
                "2026-06-02,PAYROLL,900.00,CREDIT\n")
        # what the import stored while it did not read the column
        old = "Date,Description,Amount\n" + "".join(
            line.rsplit(",", 1)[0] + "\n"
            for line in text.splitlines()[1:])
        self.door(old)
        self.assertEqual(self.rows(),
                         [("KAYAK HIRE", -20.0), ("PAYROLL", -900.0)])
        self.conn.execute(
            "UPDATE transactions SET raw = raw || jsonb_build_object("
            "'Type', CASE WHEN name = 'PAYROLL' THEN 'CREDIT'"
            " ELSE 'DEBIT' END)")
        r, _ = self.door(text)
        self.assertEqual(self.rows(),
                         [("KAYAK HIRE", 20.0), ("PAYROLL", -900.0)])


def _ofx(currency, line=""):
    return ("OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\nSECURITY:NONE\n"
            "ENCODING:USASCII\nCHARSET:1252\nCOMPRESSION:NONE\n"
            "OLDFILEUID:NONE\nNEWFILEUID:NONE\n\n<OFX><SIGNONMSGSRSV1><SONRS>"
            "<STATUS><CODE>0<SEVERITY>INFO</STATUS><DTSERVER>20260701"
            "<LANGUAGE>ENG</SONRS></SIGNONMSGSRSV1><BANKMSGSRSV1><STMTTRNRS>"
            "<TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS><STMTRS><CURDEF>"
            f"{currency}<BANKACCTFROM><BANKID>1<ACCTID>5550001<ACCTTYPE>"
            "CHECKING</BANKACCTFROM><BANKTRANLIST><DTSTART>20260601<DTEND>"
            "20260630<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260603<TRNAMT>-12.50"
            f"<FITID>1<NAME>KAYAK HIRE{line}</STMTTRN></BANKTRANLIST>"
            "<LEDGERBAL><BALAMT>1<DTASOF>20260630</LEDGERBAL></STMTRS>"
            "</STMTTRNRS></BANKMSGSRSV1></OFX>").encode()


class CurrencyTests(_Ledger):
    def test_a_statement_in_another_currency_says_so_on_every_upload(self):
        for added in (1, 0):
            r, _ = dispatch_import(self.conn, "chk", "bank", "a.ofx",
                                   _ofx("EUR"))
            self.assertEqual((r["imported"], r["warnings"]), (added, [
                "the amounts in this file are in EUR. The app shows every "
                "amount with a dollar sign and converts nothing; if your "
                "other accounts are in dollars, undo this import"]))
        self.assertEqual(self.rows(), [("KAYAK HIRE", 12.5)])

    def test_a_file_of_two_accounts_says_it_once(self):
        first = _ofx("EUR").decode()
        a, b = first.index("<STMTTRNRS>"), first.index("</BANKMSGSRSV1>")
        text = (first[:b] + first[a:b].replace("5550001", "5550002")
                + first[b:])
        r, _ = dispatch_import(self.conn, "chk", "bank", "a.ofx",
                               text.encode())
        self.assertEqual(len(r["split_accounts"]), 2)
        self.assertEqual(len(r["warnings"]), 1)

    def test_a_file_that_mixes_currencies_names_the_other_one(self):
        first = _ofx("EUR").decode()
        a, b = first.index("<STMTTRNRS>"), first.index("</BANKMSGSRSV1>")
        text = first[:b] + _ofx("USD").decode()[a:b] + first[b:]
        r = ofximport.import_ofx(self.conn, "chk", text.encode())
        self.assertGreater(len(self.rows()), 0)
        self.assertEqual(len(r["warnings"]), 1)
        self.assertRegex(r["warnings"][0], "mixes currencies.*(EUR|USD)")

    def test_a_statement_with_one_foreign_line_is_imported_and_names_it(self):
        r = ofximport.import_ofx(self.conn, "chk", _ofx(
            "USD", "<CURRENCY><CURRATE>1.3<CURSYM>CAD</CURRENCY>"))
        self.assertEqual(self.rows(), [("KAYAK HIRE", 12.5)])
        self.assertEqual(len(r["warnings"]), 1)
        self.assertIn("CAD", r["warnings"][0])

    def test_a_line_the_bank_already_converted_is_imported(self):
        r = ofximport.import_ofx(self.conn, "chk", _ofx(
            "USD", "<ORIGCURRENCY><CURRATE>1.3<CURSYM>CAD</ORIGCURRENCY>"))
        self.assertEqual((r["imported"], r["warnings"]), (1, []))
        self.assertEqual(self.rows(), [("KAYAK HIRE", 12.5)])


if __name__ == "__main__":
    unittest.main()
