"""The key an answer stores must be the same string month after month. A
hold's line carries a per-authorization code, so the offered key is the
one most of the payee's own charges carry; only a payee with no charge of
its own falls back to the hold's feed name, and then to the hold's line
(specs/payee-answers.md, rule "hold").
"""
import unittest

from oikonome.engine import merchant_dedup, payee_check

from .payee_fixtures import (BANK_NAME, HOLD_LINE, MAILER, TODAY, Shop,
                             entity)
from .util import make_db

DAY = "2026-11-16"
SECOND_KEY = "NW Mailer Inc"


class OfferedKeyTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)

    def _ask(self):
        got = payee_check.asks(self.conn, TODAY)
        self.assertEqual(len(got), 1, got)
        return got[0]

    def _two_keys(self, own=3, second=1):
        """One payee whose charges carry two feed names."""
        for n in range(own):
            self.s.mailer(f"own{n}", f"2026-0{n + 6}-16")
        for n in range(second):
            self.s.row(f"alt{n}", f"2026-0{n + 6}-20", 13.05,
                       "NW MAILER INC WEB", SECOND_KEY)
        self.s.resolve()
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, self.s.merchant("alt0"), MAILER)
        self.assertEqual(self.s.mid("alt0"), self.s.mid("own0"))

    def test_the_key_is_the_one_most_of_the_payees_charges_carry(self):
        self._two_keys()
        # the hold itself arrives under the rarer name
        self.s.hold("p1", DAY, 16.75, feed_name=SECOND_KEY)
        self.s.settle("p1", "s1", DAY, 16.75)
        q = self._ask()
        self.assertEqual((q["offered_key"], q["offered_payee"],
                          q["bank_payee"]), (MAILER, MAILER, BANK_NAME))
        self.assertNotIn("7Q2", q["offered_key"])

    def test_equal_counts_take_the_lowest_string(self):
        self._two_keys(own=2, second=2)
        self.s.hold("p1", DAY, 16.75)
        self.s.settle("p1", "s1", DAY, 16.75)
        self.assertEqual(self._ask()["offered_key"],
                         min(MAILER, SECOND_KEY))

    def test_a_payee_with_no_charge_of_its_own_offers_the_holds_feed_name(self):
        self.s.hold("p1", DAY, 16.75)
        self.s.settle("p1", "s1", DAY, 16.75)
        self.assertEqual(self._ask()["offered_key"], MAILER)

    def test_with_no_feed_name_either_the_holds_line_is_all_there_is(self):
        self.s.hold("p1", DAY, 16.75, feed_name=None)
        self.s.settle("p1", "s1", DAY, 16.75)
        q = self._ask()
        self.assertEqual(q["offered_key"], HOLD_LINE)
        self.assertEqual(q["offered_payee"], self.conn.execute(
            "SELECT m.name FROM merchant_canonical a"
            "  JOIN merchants m ON m.id = a.merchant_id"
            " WHERE a.raw_merchant = %s", (HOLD_LINE,)).fetchone()["name"])

    def test_a_key_that_answers_to_another_payee_now_is_not_offered(self):
        """The feed can give one name to two entities. The key follows the
        latest, while the first one's charges stay where they are: offered
        for them, the answer would file the charge under the other payee."""
        mine = entity(MAILER, "ent-mailer", "merchant")
        for n in range(3):
            self.s.row(f"own{n}", f"2026-0{n + 6}-16", 14.25,
                       "NORTHWIND MAILER ONLINE", MAILER, raw=mine)
        self.s.row("alt0", "2026-06-20", 13.05, "NW MAILER INC WEB",
                   SECOND_KEY, raw=mine)
        self.s.resolve()
        self.s.row("depot", "2026-10-02", 22.40, "CONTOSO DEPOT 11", MAILER,
                   raw=entity("Contoso Depot", "ent-depot", "merchant"))
        self.s.resolve()
        self.assertEqual(self.s.merchant("own0"), MAILER)
        self.assertEqual(self.s.merchant("depot"), "Contoso Depot")
        self.s.hold("p1", DAY, 16.75, feed_name=SECOND_KEY)
        self.s.settle("p1", "s1", DAY, 16.75)
        q = self._ask()
        self.assertEqual(q["offered_payee"], MAILER)
        self.assertEqual(q["offered_key"], SECOND_KEY)
        with self.conn.transaction():
            got = payee_check.answer(self.conn, "s1", "other", q["fp"],
                                     today=TODAY)
        self.assertEqual(got["payee"], MAILER)

    def test_a_pinned_charge_does_not_vote_for_its_key(self):
        self._two_keys(own=1, second=1)
        # two charges pinned under one key would tip the count if they
        # were read; unread, the two keys tie and the lowest string wins
        for n in (1, 2):
            self.s.fabrikam(f"x{n}", f"2026-10-0{n}", 30.0 + n)
        self.s.resolve()
        for n in (1, 2):
            self.s.pin(f"x{n}", key=max(MAILER, SECOND_KEY))
        self.s.hold("p1", DAY, 16.75)
        self.s.settle("p1", "s1", DAY, 16.75)
        asked = {q["txn_id"]: q for q in payee_check.asks(self.conn, TODAY)}
        self.assertEqual(asked["s1"]["offered_key"], min(MAILER, SECOND_KEY))


if __name__ == "__main__":
    unittest.main()
