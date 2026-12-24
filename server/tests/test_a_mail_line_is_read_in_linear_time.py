"""A line of a mail's text body costs time in line with its length, and is
never longer than a line a person reads.

The daily mail quotes payees, order summaries and category names, and a
restored archive can put any text in them. The mail is written on a worker
every household shares, and a pattern holds the interpreter until it ends.
Processor time of this thread is what is measured, so a busy host does not
count against it.
"""
import random
import re
import time
import unittest

from oikonome.notify import mailkit

BREAKS = "\r\n\u2028\u2029\x0b\x0c\x1c\x1d\x1e\x85"
QUICK = 1.0


class AMailLineIsReadInLinearTime(unittest.TestCase):
    def _timed(self, fn):
        at = time.thread_time()
        got = fn()
        self.assertLess(time.thread_time() - at, QUICK)
        return got

    def test_a_long_run_of_blanks_returns_at_once(self):
        # the first is short enough that a quadratic reading ends, and
        # takes many times the allowance
        for n in (40_000, 2_000_000):
            for blank in (" ", "\t", "\u00a0", "\n", " \n"):
                self._timed(lambda b=blank, n=n: mailkit.text_lines(
                    ["a" + b * (n // len(b)) + "b"]))

    def test_the_pattern_is_linear_without_the_cut(self):
        # what a line costs does not rest on its length being cut first
        for s in ("a" + " " * 40_000 + "b", "a" + " \t" * 20_000 + "b",
                  "a " * 20_000, " \n" * 20_000 + "b"):
            self._timed(lambda s=s: mailkit._LINE_BREAKS.sub(" ", s))

    def test_a_line_is_cut_to_a_readable_length(self):
        got = mailkit.one_line("x" * (mailkit.LINE_MAX + 5))
        self.assertEqual(got, "x" * (mailkit.LINE_MAX - 1) + "…")
        whole = "x" * mailkit.LINE_MAX
        self.assertEqual(mailkit.one_line(whole), whole)

    def test_every_break_still_becomes_one_blank(self):
        for b in BREAKS:
            self.assertEqual(mailkit.one_line(f"a \t{b} {b}\u00a0b"), "a b")
            self.assertEqual(mailkit.one_line(f"{b}a{b}"), " a ")
        # blanks with no break among them are the writer's own
        self.assertEqual(mailkit.one_line("  12.00  a \t b "),
                         "  12.00  a \t b ")

    def test_any_text_reads_as_the_plain_rule_says(self):
        rng = random.Random(7)
        rule = re.compile(rf"\s*[{BREAKS}]+\s*")
        for _ in range(3_000):
            s = "".join(rng.choice("ab \t\u00a0\x1f" + BREAKS)
                        for _ in range(rng.randrange(14)))
            self.assertEqual(mailkit.one_line(s), rule.sub(" ", s), repr(s))


if __name__ == "__main__":
    unittest.main()
