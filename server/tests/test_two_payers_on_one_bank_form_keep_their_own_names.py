"""A deposit with no merchant is named from its bank line, with the bank's
"LABEL:value" fields cut. When the label names who paid ("FROM:", "CREDIT:",
"CO NAME:") and its value is a word, that word IS the payer: cutting it
gives two payers one name, and one's deposit then counts as the other's
arrival. The person paid and every id stay out, and a line made only of
other fields names nobody ("?")."""
import unittest

from oikonome.engine import forecast


def name(line):
    return forecast._payer_name(None, line)


class TwoPayersOnOneBankForm(unittest.TestCase):
    def test_two_zelle_senders_keep_their_own_names(self):
        a = name("ZELLE PAYMENT FROM:WREN")
        b = name("ZELLE PAYMENT FROM:OSKAR")
        self.assertNotEqual(a, b)
        self.assertIn("Wren", a)

    def test_two_ach_credits_keep_their_payers(self):
        self.assertNotEqual(name("ACH CREDIT:TALLOWCO"),
                            name("ACH CREDIT:BRINDLE"))

    def test_a_company_name_field_is_kept(self):
        self.assertIn("Tallowco",
                      name("ORIG CO NAME:TALLOWCO ENTRY DESCR:PAYROLL"))

    def test_an_id_value_is_still_cut(self):
        s = name("ACH CREDIT:TALLOWCO ID:88412 TRACE:55501234")
        self.assertNotIn("88412", s)
        self.assertNotIn("5550", s)

    def test_the_person_paid_is_still_cut(self):
        s = name("ZELLE PAYMENT FROM:WREN TO:PELL INDN:PELL QUILL")
        self.assertNotIn("Pell", s)
        self.assertNotIn("Quill", s)

    def test_a_line_of_only_other_fields_names_nobody(self):
        """Only a sender's field gives up its value: a person paid, a memo,
        a reference or an account id never becomes the payer's name."""
        for line in ("TO:MIRELA", "MEMO:MIRELA", "REF:MKOLB",
                     "ACCT:QWERTYUI", "DES:REFUND ID:4471"):
            self.assertEqual(name(line), "?", line)

    def test_a_line_of_only_a_senders_field_names_the_sender(self):
        self.assertEqual(name("FROM:WREN"), "From Wren")

    def test_a_kept_night_under_either_earlier_form_still_matches(self):
        forms = forecast.payer_forms(None, "ZELLE PAYMENT FROM:WREN")
        # the whole line, as payers were named before any cut
        self.assertIn("Zelle Payment From:Wren", forms)
        # the cut that dropped every field's value
        self.assertIn("Zelle Payment", forms)
        self.assertIn(name("ZELLE PAYMENT FROM:WREN"), forms)

    def test_a_merchant_still_names_the_payer(self):
        self.assertEqual(forecast._payer_name("Tallowco", "ACH CREDIT:X"),
                         "Tallowco")


if __name__ == "__main__":
    unittest.main()
