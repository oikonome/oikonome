"""A W-2's boxes a and b are the employee's whole SSN and the employer's
EIN. They are kept out of what is stored, at every door a W-2 comes back
through and in the rows stored before the reader learned to leave them out.
The money boxes stay, under whatever name an older build gave them. Every
number here is invented."""

import csv
import io
import json
import pathlib
import unittest
import zipfile

import oikonome
from oikonome.engine import taxdocs
from oikonome.sync import export, restore

from .util import make_db, write_config

MIGRATION = (pathlib.Path(oikonome.__file__).parent / "db/migrations"
             / "254_a_stored_w2_keeps_no_ssn_or_ein_box.sql")
SSN, EIN = 900112222, 110000033
IDS = {"a": SSN, "b": EIN, "Box a": SSN, "box_b": EIN,
       "Employee's SSN": SSN, "employer ein": EIN,
       "a Employee's social security number": SSN,
       "social_security_no": SSN, "employer_id": EIN,
       "Employer ID no.": EIN, "federal_tax_id": EIN, "tin": SSN}
MONEY = {"1": 5100.0, "box2": 610.0, "12a": 70.0, "12b": 80.0,
         "3 social security wages": 5100.0,
         "social_security_tax": 316.2, "federal_income_tax": 610.0}


class W2Boxes(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.addCleanup(self.conn.close)

    def stored(self):
        return [r["amounts"] for r in self.conn.execute(
            "SELECT amounts FROM income_documents ORDER BY id").fetchall()]

    def test_the_rule_names_the_two_boxes_and_nothing_else(self):
        self.assertEqual(taxdocs.w2_without_ids({**IDS, **MONEY}), MONEY)

    def test_stored_rows_and_held_forms_are_cut_once(self):
        other = {"a": 12.0}
        for i, form, amounts in ((1, "W-2", {**IDS, **MONEY}),
                                 (2, "W-2", None), (3, "1099-INT", other)):
            self.conn.execute(
                "INSERT INTO income_documents (id, year, form, owner,"
                " amounts) VALUES (%s, 2024, %s, 'primary', %s)",
                (i, form, json.dumps(amounts)))
        held = [{"form": "1099-INT", "amounts": other},
                {"form": "W-2", "year": 2024, "amounts": {**IDS, **MONEY}},
                {"form": "W-2", "amounts": None}, "not a form"]
        self.conn.execute(
            "INSERT INTO income_uploads (id, kind, removed_at,"
            " held_documents) VALUES (1, 'w2', now(), %s)",
            (json.dumps(held),))
        sql = MIGRATION.read_text()
        for _again in range(2):
            self.conn.execute(sql)
            self.assertEqual(self.stored(), [MONEY, None, other])
            self.assertEqual(
                self.conn.execute("SELECT held_documents FROM income_uploads"
                                  ).fetchone()["held_documents"],
                [held[0], {**held[1], "amounts": MONEY}, *held[2:]])
        data = export.build_zip(self.conn)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            text = "".join(z.read(n).decode("utf-8", "replace")
                           for n in z.namelist() if n.endswith(".csv"))
        self.assertNotIn(str(SSN), text)

    def test_a_removed_document_put_back_brings_no_id_back(self):
        got = taxdocs._held_form({"year": 2024, "form": "W-2",
                                  "amounts": {"a": SSN, "1": 5.0}})
        self.assertEqual(got["amounts"], {"1": 5.0})

    def test_an_archive_from_before_lands_without_them_and_once(self):
        row = {"id": "1", "year": "2024", "form": "W-2", "owner": "primary",
               "payer": "Invented Works", "ein_last4": "",
               "primary_amount": "5100",
               "amounts": json.dumps({**IDS, **MONEY}), "notes": ""}
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=list(row))
        w.writeheader()
        w.writerow(row)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("income_documents.csv", s.getvalue())
        for _again in range(2):
            restore.restore_zip(self.conn, buf.getvalue())
            self.assertEqual(self.stored(), [MONEY])


if __name__ == "__main__":
    unittest.main()
