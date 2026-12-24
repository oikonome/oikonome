"""Two answers "the bank is right" for one account, bank line and payee
silence that pair, so a payee the bank really does file there is not
asked about every month. Silence is kept per rule: one earned by charges
with no hold must not hide a later charge whose own hold disagrees
(specs/payee-answers.md, "Silence").
"""
import unittest

from oikonome.engine import merchant_dedup, payee_check

from .payee_fixtures import MAILER, TODAY, Shop
from .util import make_db

SECOND_KEY = "NW Mailer Inc"


class SilencedPairTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)

    def _asked(self):
        return {q["txn_id"]: q["rule"]
                for q in payee_check.asks(self.conn, TODAY)}

    def _three_with_holds(self):
        return [self.s.misfiled(n, day=f"2026-{8 + n:02d}-16", amount=19.0 + n)
                for n in (1, 2, 3)]

    def test_one_answer_is_not_enough(self):
        a, b, c = self._three_with_holds()
        self.s.answer(a, "bank")
        self.assertEqual(self._asked(), {b: "hold", c: "hold"})

    def test_two_answers_silence_the_pair(self):
        a, b, c = self._three_with_holds()
        self.s.answer(a, "bank")
        self.s.answer(b, "bank")
        self.assertEqual(self._asked(), {})

    def test_an_answer_changed_back_no_longer_counts(self):
        a, b, c = self._three_with_holds()
        self.s.answer(a, "bank")
        self.s.answer(b, "bank")
        self.s.pin(b)
        self.assertEqual(self._asked(), {c: "hold"})

    def test_an_answer_on_a_charge_the_feed_withdrew_no_longer_counts(self):
        a, b, c = self._three_with_holds()
        self.s.answer(a, "bank")
        self.s.answer(b, "bank")
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s", (b,))
        self.assertEqual(self._asked(), {c: "hold"})

    def test_two_keys_of_one_payee_are_one_pair(self):
        a, b, c = self._three_with_holds()
        self.s.row("alt0", "2026-07-20", 13.05, "NW MAILER INC WEB",
                   SECOND_KEY)
        self.s.resolve()
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, self.s.merchant("alt0"), MAILER)
        self.s.answer(a, "bank", key=MAILER)
        self.s.answer(b, "bank", key=SECOND_KEY)
        self.assertEqual(self._asked(), {})

    def test_the_same_line_on_another_account_is_its_own_pair(self):
        a, b, _c = self._three_with_holds()
        self.s.answer(a, "bank")
        self.s.answer(b, "bank")
        self.s.hold("pc", "2026-11-12", 27.35, account="card")
        other = self.s.settle("pc", "sc", "2026-11-12", 27.35,
                              account="card")
        self.assertEqual(self._asked(), {other: "hold"})

    def test_silence_earned_without_a_hold_does_not_hide_a_hold_that_disagrees(self):
        first = self.s.misfiled(1, day="2026-08-16", amount=20.0)
        self.s.pin(first)
        bare = [self.s.fabrikam(f"b{n}", f"2026-{8 + n:02d}-18", 30.0 + n)
                for n in (1, 2, 3)]
        self.s.resolve()
        self.assertEqual(self._asked(), dict.fromkeys(bare, "repeat"))
        self.s.answer(bare[0], "bank", rule="repeat")
        self.s.answer(bare[1], "bank", rule="repeat")
        # the third charge with no hold is not asked about any more
        self.assertEqual(self._asked(), {})
        # one whose own hold says the mailer still is
        held = self.s.misfiled(4, day="2026-11-14", amount=20.0)
        self.assertEqual(self._asked(), {held: "hold"})


if __name__ == "__main__":
    unittest.main()
