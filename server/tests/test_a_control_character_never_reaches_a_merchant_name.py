"""A control character in a descriptor never reaches a merchant's name.

A garbled export or an old archive can carry control characters inside a
bank line. The string clean uses a few of them internally to hold a token
together through its scrub, so one arriving from outside could pass as
already cleaned and land in the name verbatim. Every merchant endpoint
refuses a name with a control character in it, so that merchant could be
neither opened nor renamed, and a payee whose lines differ only by one
would split into two merchants. So a control character is read as a word
break, which is what it was before the clean had marks of its own: a file
that declares Latin-1 while sending Windows bytes delivers its en dash as
U+0096 ("SHELL\x96OIL" is Shell Oil, not Shelloil). The one exception is
that encoding's apostrophe, U+0092, which joins like an apostrophe.

Every name here is invented.
"""
import json
import pathlib
import random
import unittest

from oikonome.engine.merchant_dedup import canonical_merchant as cm

from .test_digit_tokens_in_merchant_names import (MUST_DIFFER,
                                                  MUST_STAY_MERGED)

CORPUS = pathlib.Path(__file__).with_name("fixtures") / "merchant_corpus.jsonl"
# every C0 and C1 control but the Windows apostrophe
INVISIBLE = [chr(c) for c in list(range(0x00, 0x20)) + list(range(0x7f, 0xa0))
             if c != 0x92]


def _raws():
    raws = {r["raw"] for r in map(json.loads, CORPUS.read_text(
        encoding="utf-8").splitlines()) if not r.get("verbatim")}
    return sorted(raws | {x for p in MUST_DIFFER + MUST_STAY_MERGED for x in p})


def _controlled(s: str) -> bool:
    return any(ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f for c in s)


class ControlCharacterTests(unittest.TestCase):
    def test_a_doubled_internal_mark_cleans_like_the_plain_line(self):
        self.assertEqual(cm("\x02\x02ACME STORE"), cm("ACME STORE"))
        self.assertEqual(cm("\x02ACME STORE"), cm("ACME STORE"))
        self.assertEqual(cm("\x02\x02 2ND STREET CAFE"), "2nd Street Cafe")
        self.assertEqual(cm("\x01Q&X BANK\x00"), cm("Q&X BANK"))

    def test_a_control_character_anywhere_reads_as_a_space(self):
        rnd = random.Random(1126)
        moved = []
        for raw in _raws():
            for _ in range(4):
                at = rnd.randrange(len(raw) + 1)
                n = rnd.randint(1, 2)
                bad = raw[:at] + rnd.choice(INVISIBLE) * n + raw[at:]
                spaced = raw[:at] + " " * n + raw[at:]
                if cm(bad) != cm(spaced):
                    moved.append(f"{bad!r} -> {cm(bad)!r}, not {cm(spaced)!r}")
        self.assertEqual(moved, [], "\n".join(moved[:20]))

    def test_no_cleaned_name_holds_a_control_character(self):
        rnd = random.Random(7)
        for raw in _raws():
            bad = "".join(c + (rnd.choice(INVISIBLE) if rnd.random() < .2
                               else "") for c in raw)
            self.assertFalse(_controlled(cm(bad)), repr(bad))

    def test_a_windows_byte_read_as_latin_1_keeps_the_words_apart(self):
        self.assertEqual(cm("SHELL\x96OIL 5741"), cm("SHELL OIL 5741"))
        self.assertEqual(cm("AMAZON\x97MKTPLACE"), cm("AMAZON MKTPLACE"))
        for c in "\x95\x07\x1b\x7f\x1a\x08":
            self.assertEqual(cm(f"ACME{c}STORE"), cm("ACME STORE"), repr(c))
        # its apostrophe joins, and its quote marks read like quote marks
        self.assertEqual(cm("JOE\x92S PIZZA"), cm("JOE'S PIZZA"))
        self.assertEqual(cm("\x93QUILLO\x94 MARKET"), cm('"QUILLO" MARKET'))

    def test_a_tab_or_line_break_is_a_word_break(self):
        self.assertEqual(cm("QUILLO\tMARKET"), cm("QUILLO MARKET"))
        self.assertEqual(cm("QUILLO\nMARKET\r"), cm("QUILLO MARKET"))


if __name__ == "__main__":
    unittest.main()
