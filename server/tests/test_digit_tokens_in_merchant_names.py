"""A leading ordinal, or a short code standing in for the whole name, is part
of a merchant's name; every other number keeps the reading it had.

"2ND STREET CAFE" and "4TH STREET CAFE" are two businesses, "1ST BANK" is
not "Bank", "A1 STORAGE" is not "Storage". Cut to the words that are left,
each fuses with every other business sharing them: one merchant page shows
both histories and takes one category rule and one bill.

The opposite failure costs a household more, so the rule is narrow. Most
digits a bank prints in front are references: an order or terminal number
("123 QUILLO"), a spaced date or time ("12 34 ACME"), a ticket or lane code
("T1 BLUE KETTLE"). Kept, each splits one business into a merchant per
order, per day or per lane. So:

* an ordinal before the first word is name (an order number is never
  written as one), unless a reference word follows it ("2ND NOTICE",
  "1ST QTR"); a processor wrapper in front changes nothing, since what
  follows it is the merchant's own name;
* a short letter-and-digit code before the first word is name only when
  dropping it would leave nothing, or one word that names a kind of
  business;
* a line whose only name-like token would be that ordinal or code beside
  bank words ("1ST AUTO PMT", "A1 WEB") keeps its old reading;
* plain numbers, codes beside a distinctive name, and every digit after
  the first word read as they did before.

Every name here is invented.
"""
import json
import pathlib
import unittest

from oikonome.engine.merchant_dedup import canonical_merchant as cm

CORPUS = pathlib.Path(__file__).with_name("fixtures") / "merchant_corpus.jsonl"

# Pairs that are two businesses and must stay two merchants.
MUST_DIFFER = [
    ("2ND STREET CAFE", "4TH STREET CAFE"),
    ("2ND STREET CAFE", "STREET CAFE"),
    ("1ST NATIONAL BANK", "2ND NATIONAL BANK"),
    ("1ST BANK", "QUILLO BANK"),
    ("1ST BANK", "BANK"),
    ("21ST CENTURY INS", "CENTURY INS"),
    ("1ST CHOICE AUTO", "2ND CHOICE AUTO"),
    ("22ND ST GRILL", "23RD ST GRILL"),
    ("5TH AVE DELI", "3RD AVE DELI"),
    ("1ST QZ BANK", "QZ BANK"),
    ("101ST AIRBORNE SURPLUS", "AIRBORNE SURPLUS"),
    ("9TH LANE BAKERY", "10TH LANE BAKERY"),
    ("1ST MORTGAGE", "2ND MORTGAGE"),
    ("A1 STORAGE", "B2 STORAGE"),
    ("A1 STORAGE", "STORAGE"),
    ("B2B SUPPLY", "B2C SUPPLY"),
    ("3M SERVICE", "4M SERVICE"),
    ("K9 GROOMING", "GROOMING"),
    ("A1 TOWING", "TOWING"),
    ("H2 FITNESS", "FITNESS"),
    ("Q7 MARKET", "MARKET"),
    # different names that must stay apart once their numbers are cut
    ("Q DEPOT #12", "V DEPOT 0042"),
    ("MOTEL 9", "MOTEL 6"),
    ("Q&X BANK", "Q.R. BANK"),
    ("U-HAUL #12", "HAUL CO"),
    ("9-LANTERN", "LANTERN"),
    ("7 ELEVEN", "ELEVEN"),
    ("88 GAS 0123", "GAS"),
    ("99 RANCH MARKET", "RANCH MARKET"),
]

# Pairs that are one business and must stay one merchant.
MUST_STAY_MERGED = [
    ("WALMART #1234", "WALMART #5678"),
    ("WALMART 00123", "WALMART 4567"),
    ("STARBUCKS 00123", "STARBUCKS #4567"),
    ("SHELL OIL 57444", "SHELL OIL 12345678"),
    ("KROGER #123", "KROGER 0456"),
    ("CHEVRON 0098765", "CHEVRON #12"),
    ("TARGET 00012345", "TARGET 4567"),
    ("QUILLO 11/17", "QUILLO 11/18 09:41"),
    ("11/17 QUILLO", "11-18 QUILLO"),
    ("09:41 QUILLO", "QUILLO"),
    ("1234 QUILLO", "0567 QUILLO"),
    ("0042 QUILLO", "0099 QUILLO"),
    ("2K3JD9 QUILLO", "7Q4ZZ1 QUILLO"),
    ("QUILLO XXXX1234", "QUILLO *5678"),
    ("QUILLO 555-123-4567", "QUILLO"),
    ("QUILLO 2ND", "QUILLO"),
    ("QUILLO 29TH ST", "QUILLO"),
    ("BLUE KETTLE 5TH ST", "BLUE KETTLE"),
    ("SAMPLE DINER 62701", "SAMPLE DINER"),
    # an order, terminal or ticket number in front is not a name
    ("123 QUILLO", "124 QUILLO"),
    ("123 QUILLO", "QUILLO"),
    ("112 QUILLO MKTP", "113 QUILLO MKTP"),
    ("12 34 ACME", "ACME"),
    ("09 15 ACME", "ACME"),
    ("POS 123 QUILLO", "POS 456 QUILLO"),
    ("POS A1 QUILLO", "POS QUILLO"),
    ("T1 BLUE KETTLE", "T2 BLUE KETTLE"),
    ("K2 ACME", "ACME"),
    ("AB12CD ACME", "ACME"),
    ("12A QUILLO", "QUILLO"),
    ("A1 ACME", "B2 ACME"),
    # one sign, several spellings
    ("2ND STREET CAFE #12", "2ND STREET CAFE 00340"),
    ("2ND STREET CAFE", "2nd Street Cafe"),
    ("A1 STORAGE 0042", "A1 STORAGE #77"),
    ("A1 STORAGE", "A-1 STORAGE"),
    ("B2B SUPPLY", "B-2-B SUPPLY"),
    ("76 - SPRINGFIELD", "76 SPRINGFIELD"),
    ("76 - SPRINGFIELD", "76-SPRINGFIELD"),
    # one name written with and without its punctuation, accent or number
    ("7-ELEVEN #1", "7ELEVEN"),
    ("7ELEVEN", "SEVEN ELEVEN"),
    ("99 RANCH MARKET", "99-RANCH MARKET"),
    ("JUNIPER'S MARKET", "JUNIPERS MARKET"),
    ("CAFÉ CONTOSO", "CAFE CONTOSO"),
    ("12 MAIN ST DELI", "4512 MAIN ST DELI"),
    ("MOTEL 9 #7716", "MOTEL 9 #3307"),
    ("Q DEPOT #5813", "Q DEPOT 3307"),
    ("24/7 GAS", "7 GAS"),
    # an ordinal before a reference word is the bank's, not the name's
    ("2ND NOTICE ACME", "3RD NOTICE ACME"),
    ("1ST QTR TAX", "2ND QTR TAX"),
    ("3RD PARTY QUILLO", "4TH PARTY QUILLO"),
    ("21ST NOV ACME", "22ND NOV ACME"),
    ("2ND INSTALLMENT QUILLO", "3RD INSTALLMENT QUILLO"),
    ("1ST REMINDER ACME", "2ND REMINDER ACME"),
]

# What a processor or card wrapper leaves is the merchant's own name, so the
# wrapped and bare lines of one business clean the same.
WRAPPERS = ("SQ *", "TST* ", "PAYPAL *", "PP*", "POS ", "POS DEBIT ",
            "GOOGLE *", "CHKCARD ", "DBT CRD ")
WRAPPED_NAMES = ("2ND STREET CAFE", "A1 STORAGE", "1ST BANK ATM", "3M",
                 "1ST QZ BANK", "B2B SUPPLY", "QUILLO MARKET", "76 FUEL",
                 "123 QUILLO", "K2 ACME", "5TH AVE DELI")

# A bank shorthand the wrapper cut does not know, glued to the name by its
# asterisk: the head behind it is still the merchant's.
GLUED_WRAPPERS = ("DD *", "PY *")
GLUED_NAMES = ("2ND STREET CAFE", "A1 STORAGE", "1ST BANK ATM", "B2B SUPPLY")

# Lines whose other words are all bank words, or numbers, keep their old
# reading: the ordinal or code alone is not a name for them, and the bare
# code would fuse every payer that prints it ("W2 2025" from two employers).
BANK_WORDS_ONLY = ("1ST AUTO PMT", "1ST ONLINE", "1ST BILL PAY", "A1 WEB",
                   "A1 PMT", "3M ONLINE", "W2 2025", "K1 2025", "Q4 2025")


class DigitTokensInMerchantNamesTests(unittest.TestCase):
    def test_two_businesses_told_apart_by_a_number_stay_two(self):
        fused = [f"{a!r} and {b!r} both clean to {cm(a)!r}"
                 for a, b in MUST_DIFFER if cm(a) == cm(b)]
        self.assertEqual(fused, [], "\n".join(fused))

    def test_one_business_seen_with_different_references_stays_one(self):
        split = [f"{a!r} -> {cm(a)!r} but {b!r} -> {cm(b)!r}"
                 for a, b in MUST_STAY_MERGED if cm(a) != cm(b)]
        self.assertEqual(split, [], "\n".join(split))

    def test_a_leading_ordinal_never_leaves_only_the_generic_word(self):
        self.assertEqual(cm("1ST BANK"), "1st Bank")
        self.assertEqual(cm("2ND STREET CAFE"), "2nd Street Cafe")
        self.assertEqual(cm("22ND ST GRILL"), "22nd St Grill")

    def test_a_code_is_kept_only_where_dropping_it_leaves_a_kind_of_business(self):
        self.assertEqual(cm("A1 STORAGE"), "A-1 Storage")
        self.assertEqual(cm("3M"), "3-M")
        self.assertEqual(cm("T1 BLUE KETTLE"), "Blue Kettle")
        self.assertEqual(cm("K2 ACME"), "Acme")

    def test_the_initialism_after_a_leading_ordinal_keeps_its_capitals(self):
        self.assertEqual(cm("1ST QZ BANK"), "1st QZ Bank")

    def test_plain_leading_numbers_read_as_they_did(self):
        self.assertEqual(cm("123 QUILLO"), "Quillo")
        self.assertEqual(cm("12 GAS STATION 4411"), "Gas Station")
        self.assertEqual(cm("76 FUEL"), "76 Fuel")
        self.assertEqual(cm("24/7 GAS"), "7 Gas")

    def test_a_number_beside_a_configured_city_is_kept(self):
        self.assertEqual(cm("76 - SPRINGFIELD", ("Springfield",)),
                         "76-Springfield")

    def test_a_wrapper_in_front_changes_nothing(self):
        moved = [f"{w + x!r} -> {cm(w + x)!r} but {x!r} -> {cm(x)!r}"
                 for w, names in ((w, WRAPPED_NAMES) for w in WRAPPERS)
                 for x in names if cm(w + x) != cm(x)]
        moved += [f"{w + x!r} -> {cm(w + x)!r} but {x!r} -> {cm(x)!r}"
                  for w in GLUED_WRAPPERS for x in GLUED_NAMES
                  if cm(w + x) != cm(x)]
        self.assertEqual(moved, [], "\n".join(moved))

    def test_an_ordinal_or_code_beside_only_bank_words_is_not_a_name(self):
        for raw in BANK_WORDS_ONLY:
            self.assertEqual(cm(raw), raw, raw)
        # the bare sign itself still prints in its hyphen spelling
        self.assertEqual(cm("3M"), "3-M")
        self.assertEqual(cm("A1 #0042"), "A-1")

    def test_every_cleaned_name_cleans_to_itself(self):
        raws = {r["raw"] for r in map(json.loads, CORPUS.read_text(
            encoding="utf-8").splitlines()) if not r.get("verbatim")}
        raws |= {x for pair in MUST_DIFFER + MUST_STAY_MERGED for x in pair}
        raws |= {w + x for w in WRAPPERS for x in WRAPPED_NAMES}
        raws |= {w + x for w in GLUED_WRAPPERS for x in GLUED_NAMES}
        raws |= set(BANK_WORDS_ONLY)
        moved = [f"{r!r} -> {cm(r)!r} -> {cm(cm(r))!r}"
                 for r in sorted(raws) if cm(cm(r)) != cm(r)]
        self.assertEqual(moved, [], "\n".join(moved))


if __name__ == "__main__":
    unittest.main()
