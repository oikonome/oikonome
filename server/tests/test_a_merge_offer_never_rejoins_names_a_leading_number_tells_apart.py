"""Two merchants the string clean keeps apart by a leading ordinal or code
are never offered back to a person as one.

The clean reads "2ND STREET CAFE" and "4TH STREET CAFE" as two businesses.
The merge proposer's normal form drops every token with a digit in it, so
both would compare as "street cafe", read as "the same name spelled
differently", and that reason overrides even a category disagreement: the
household would be asked to fuse the two again, and one tap would do it.
So a pair that differs only by such a head is vetoed, and so is a family
that would gather two different heads through a third spelling. Every
other offer is the one it was.

Every name here is invented.
"""
import unittest
from collections import Counter

from oikonome.engine import merchant_merge as mm
from oikonome.engine.merchant_dedup import canonical_merchant


def _cand(name, raws=None, *, rows=6, category="FOOD AND DRINK"):
    return {"id": name, "name": name, "rows": rows, "inflow": 0,
            "raws": raws or [name], "samples": [name.upper()],
            "stems": set(), "entity": None, "parent": False,
            "manual": False, "category": category, "median": 20.0,
            "mcc": None, "city": None, "p2p": False, "labels": {}}


def _pairs(names):
    props = mm.propose([_cand(n, rows=40 - i) for i, n in enumerate(names)], [])
    return {(p["from"]["name"], p["into"]["name"]) for p in props}


TOLD_APART = [
    ("2ND STREET CAFE", "4TH STREET CAFE"),
    ("2ND STREET CAFE", "STREET CAFE"),
    ("1ST NATIONAL BANK", "2ND NATIONAL BANK"),
    ("1ST BANK", "BANK"),
    ("21ST CENTURY INS", "CENTURY INS"),
    ("5TH AVE DELI", "3RD AVE DELI"),
    ("A1 STORAGE", "B2 STORAGE"),
    ("A1 STORAGE", "STORAGE"),
]


class LeadingNumberMergeOfferTests(unittest.TestCase):
    def test_two_names_told_apart_by_a_leading_number_are_not_offered(self):
        for a_raw, b_raw in TOLD_APART:
            a, b = canonical_merchant(a_raw), canonical_merchant(b_raw)
            self.assertNotEqual(a, b, "the clean must already tell them apart")
            self.assertEqual(_pairs([a, b]), set(), (a, b))
            self.assertIn("a number in front of the name tells them apart",
                          mm.vetoes(_cand(a), _cand(b), Counter()))

    def test_a_third_spelling_does_not_gather_two_heads_into_one_offer(self):
        pairs = _pairs(["A-1 Storage", "A-2 Storage", "A Storage"])
        # at most one of them pairs with the spaced spelling; the two heads
        # never end up on one survivor
        self.assertLessEqual(len(pairs), 1)
        self.assertNotIn(("A-2 Storage", "A-1 Storage"), pairs)
        self.assertNotIn(("A-1 Storage", "A-2 Storage"), pairs)

    def test_names_with_a_head_beside_a_family_leave_its_offers_alone(self):
        plain = _pairs(["Bramble Bakery", "Bramble Bakery Co",
                        "Brambles Bakery"])
        self.assertEqual(len(plain), 2)
        with_heads = _pairs(["Bramble Bakery", "Bramble Bakery Co",
                             "Brambles Bakery", "1st Bramble Bakery",
                             "2nd Bramble Bakery"])
        self.assertEqual(with_heads, plain)

    def test_the_offers_that_never_hinged_on_a_head_are_still_made(self):
        self.assertIn(("Storage", "1-Storage"),
                      _pairs(["1-Storage", "Storage"]))
        self.assertIn(("K Grooming", "K-9 Grooming"),
                      _pairs(["K-9 Grooming", "K Grooming"]))
        self.assertIn(("13-Quillo", "12-Quillo"),
                      _pairs(["12-Quillo", "13-Quillo"]))


if __name__ == "__main__":
    unittest.main()
