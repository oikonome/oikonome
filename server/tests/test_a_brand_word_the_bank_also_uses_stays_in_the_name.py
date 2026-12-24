"""A word a bank also prints as filler ("AUTO", "FOR", "FUTURE", "BILL")
is part of the name when it stands in front of a merchant's one remaining
word. Dropping it reduces the name to a lone shared word and fuses
different businesses ("AUTO TRIM" and "THE TRIM" both read "Trim"), which
canonical_merchant promises never to do. The same word beside a bank's
own payment words ("AUTO PAY", "BILL PAY") is still noise."""

import unittest

from oikonome.engine import merchant_dedup


def canon(s):
    return merchant_dedup.canonical_merchant(s)


class BrandWordBeforeALoneNameTests(unittest.TestCase):
    def test_the_brand_word_stays(self):
        cases = {
            "AUTO TRIM #12": "Auto Trim",
            "The Auto Shop": "Auto Shop",
            "AUTO ZONE #1234": "Auto Zone",
            "Future Quillo": "Future Quillo",
            "For Quillo": "For Quillo",
        }
        got = {raw: canon(raw) for raw in cases}
        self.assertEqual(got, cases)

    def test_different_businesses_stay_apart(self):
        for a, b in (("AUTO TRIM #12", "The Trim"),
                     ("The Auto Shop", "THE SHOP"),
                     ("FUTURE QUILLO", "QUILLO")):
            self.assertNotEqual(canon(a), canon(b), (a, b))

    def test_a_bank_payment_phrase_is_still_noise(self):
        cases = {
            "AUTO PAY NETFLIX": "Netflix",
            "NETFLIX AUTO PAY": "Netflix",
            "BILL PAY QUILLOWAY": "Quilloway",
            "WEB PMT QUILLOWAY": "Quilloway",
            "QUILLOWAY ONLINE PAYMENT": "Quilloway",
            "THE TRIM": "Trim",
            "Pinecrest Tutoring ACH": "Pinecrest Tutoring",
        }
        got = {raw: canon(raw) for raw in cases}
        self.assertEqual(got, cases)

    def test_cleaning_is_idempotent_on_a_kept_brand_word(self):
        for raw in ("AUTO TRIM #12", "For Quillo", "Future Quillo"):
            once = canon(raw)
            self.assertEqual(canon(once), once, raw)


if __name__ == "__main__":
    unittest.main()
