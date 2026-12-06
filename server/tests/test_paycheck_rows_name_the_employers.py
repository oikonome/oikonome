"""Each paycheck series row names the employer its bank descriptions carry
when one payer — a payroll processor — has more than one series
(specs/business-books.md, "Rows name the employers"): the payee and a
description cut to 80 characters can read the same for two employers.
"""
import datetime as dt

from .test_a_paycheck_answer_covers_the_deposits_it_was_given_for import (
    STABLE, _Fold, _variant)
from .test_this_years_paychecks_close_the_wage_base import _fortnights

MILLS, FOUNDRY = "GUSTO PAY INVENTED MILLS", "GUSTO PAY INVENTED FOUNDRY"
# the kind of long bank line whose employer comes after the 80th character
LONG = ("ORIG CO NAME GUSTO ORIG ID 0000000000 DESC DATE 0000 CO ENTRY "
        "DESCR PAYROLL SEC PPD INVENTED {} TRN 0000")


class PaycheckRowsNameTheEmployersTests(_Fold):
    def _two(self, a, b, b_account="chk"):
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._at(d, 12_000.0, a, "Gusto", "chk")
            self._at(d + dt.timedelta(days=1), 9_000.0, b, "Gusto", b_account)

    def _employers(self):
        return {s["description"]: s["employer"] for s in self._series()}

    def test_two_employers_through_one_processor_are_named(self):
        self._two(MILLS, FOUNDRY)
        self.assertEqual(self._employers(),
                         {MILLS: "MILLS", FOUNDRY: "FOUNDRY"})

    def test_only_the_description_the_row_prints_is_read(self):
        """A name past the 80 characters the row prints is not read: the
        row would name words nobody can see beside it."""
        self._two(LONG.format("MILLS"), LONG.format("FOUNDRY"))
        rows = self._series()
        self.assertEqual(len({s["description"] for s in rows}), 1, rows)
        self.assertEqual([s["employer"] for s in rows], [None, None])

    def test_a_bank_lines_person_and_id_fields_are_never_named(self):
        """The fields after "IND ID" and "IND NAME" name the person paid
        and their id; a "NAME:" or "ID:" label's value is a field, not
        the description's words."""
        line = "PAYROLL INVENTED {} ORIG ID:{} IND ID:{} IND NAME:{} INVENTEDA"
        self._two(line.format("MILLS", "QXZKA", "EMPXQ", "PAT"),
                  line.format("FOUNDRY", "PLMOK", "EMPRT", "LEE"))
        self.assertEqual(sorted(self._employers().values()),
                         ["FOUNDRY", "MILLS"])

    def test_a_short_person_field_and_any_labelled_field_are_cut(self):
        line = "PAYROLL INVENTED {} CO:{} INDN:{} INVENTEDA"
        self._two(line.format("MILLS", "QXZKA", "MORGAN"),
                  line.format("FOUNDRY", "PLMOK", "AVERY"))
        self.assertEqual(sorted(self._employers().values()),
                         ["FOUNDRY", "MILLS"])

    def test_a_line_that_is_all_fields_names_nobody(self):
        line = ("ORIG CO NAME:GUSTO ORIG ID:QXZKAB DESC DATE:{} CO ENTRY "
                "DESCR:PAYROLL SEC:PPD IND ID:{} IND NAME:{} INVENTEDA {}")
        self._two(line.format("260102", "EMPXQ", "PAT", "MILLS"),
                  line.format("260109", "EMPRT", "LEE", "FOUNDRY"))
        self.assertEqual([s["employer"] for s in self._series()],
                         [None, None])

    def test_payroll_words_and_the_payers_name_are_left_out(self):
        self._two("GUSTO PAYROLL INVENTED MILLS",
                  "GUSTO DIRECT DEPOSIT INVENTED FOUNDRY")
        self.assertEqual(sorted(self._employers().values()),
                         ["FOUNDRY", "MILLS"])

    def test_a_household_members_name_is_never_named(self):
        """A person's name with no field label reads like an employer's
        words; a first or last name of a member the household entered is
        left out."""
        self.conn.execute(
            "INSERT INTO entity_membership (entity_id, member_name, "
            "ownership_pct) VALUES (%s, 'Jane Inventeda', 100)",
            (self.ent["id"],))
        self._two("GUSTO PAY JANE INVENTEDA MILLS", FOUNDRY)
        self.assertEqual(self._employers(),
                         {"GUSTO PAY JANE INVENTEDA MILLS": "MILLS",
                          FOUNDRY: "INVENTED FOUNDRY"})

    def test_a_members_name_is_matched_as_a_bank_spells_it(self):
        """A bank line carries a name without accents, apostrophes or
        hyphens: the member's name is compared in that form, part by part
        and joined."""
        for name in ("José Núñez", "Pat O'Brien", "Mary-Kate Example"):
            self.conn.execute(
                "INSERT INTO entity_membership (entity_id, member_name, "
                "ownership_pct) VALUES (%s, %s, 30)", (self.ent["id"], name))
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._at(d, 12_000.0, "GUSTO PAY JOSE NUNEZ MILLS", "Gusto", "chk")
            self._at(d + dt.timedelta(days=1), 9_000.0,
                     "GUSTO PAY OBRIEN FOUNDRY", "Gusto", "chk")
            self._at(d + dt.timedelta(days=2), 7_000.0,
                     "GUSTO PAY MARYKATE WORKS", "Gusto", "chk")
        self.assertEqual(self._employers(),
                         {"GUSTO PAY JOSE NUNEZ MILLS": "MILLS",
                          "GUSTO PAY OBRIEN FOUNDRY": "FOUNDRY",
                          "GUSTO PAY MARYKATE WORKS": "WORKS"})

    def test_a_word_another_series_of_the_payer_carries_is_not_named(self):
        """Words that do not tell this series from every other series of
        the payer (one person's name on two of three) are not named."""
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._at(d, 12_000.0, "GUSTO PAY JANE MILLS", "Gusto", "chk")
            self._at(d + dt.timedelta(days=1), 9_000.0,
                     "GUSTO PAY JANE FOUNDRY", "Gusto", "chk")
            self._at(d + dt.timedelta(days=2), 7_000.0,
                     "GUSTO PAY LEEMOR WORKS", "Gusto", "chk")
        self.assertEqual(self._employers(),
                         {"GUSTO PAY JANE MILLS": "MILLS",
                          "GUSTO PAY JANE FOUNDRY": "FOUNDRY",
                          "GUSTO PAY LEEMOR WORKS": "LEEMOR WORKS"})

    def test_a_series_of_one_deposit_names_nobody(self):
        """One check's words may be a reference that check alone carries:
        only words at least two of the series' deposits carry are read."""
        for d in _fortnights(dt.date(2026, 1, 2)):
            self._at(d, 12_000.0, MILLS, "Gusto", "chk")
        self._at(dt.date(2026, 3, 4), 9_000.0, FOUNDRY + " QXZKAB", "Gusto",
                 "chk")
        self.assertEqual(self._employers(),
                         {MILLS: "MILLS", FOUNDRY + " QXZKAB": None})

    def test_a_payer_with_one_series_names_nobody(self):
        self._stable()
        self.assertEqual([s["employer"] for s in self._series()], [None])

    def test_the_same_description_into_two_accounts_names_nobody(self):
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('sav','it1','Test Savings',"
            "'depository','savings',0)")
        self._two(MILLS, MILLS, b_account="sav")
        self.assertEqual([s["employer"] for s in self._series()],
                         [None, None])

    def test_a_folded_series_names_only_what_all_its_deposits_carry(self):
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('sav','it1','Test Savings',"
            "'depository','savings',0)")
        self._stable(name=MILLS, merchant="Gusto")
        self._variants(5, name=MILLS, merchant="Gusto")
        self._stable(name=FOUNDRY, merchant="Gusto", amount=9_000.0,
                     account="sav", shift=1)
        by_account = {s["account"]: s["employer"] for s in self._series()}
        self.assertEqual(by_account,
                         {"Test Checking": "MILLS", "Test Savings": "FOUNDRY"})
        self.assertNotIn(_variant(STABLE, 0).split()[-1],
                         by_account["Test Checking"])
