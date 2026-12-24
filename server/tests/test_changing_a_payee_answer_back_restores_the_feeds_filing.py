"""Changing an answer is the same request with the other verdict and the
current fingerprint. Back to "the bank is right", the feed's name returns
to the row, the resolver files it by the feed again, and the store
matcher takes it back on its next run (specs/payee-answers.md).
"""
import dataclasses
import re
import unittest

from oikonome.engine import llm_categorize, payee_check, store_match

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop

STORE = dataclasses.replace(store_match.AMAZON,
                            name_re=re.compile(r"fabrikam", re.IGNORECASE))


class ChangingAnAnswerTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.t,))
        self.home = self.s.mid(self.t)

    def _say(self, verdict):
        r = say(self.client, self.t, verdict, shown(self.client, self.t)["fp"])
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_other_then_bank_then_other(self):
        self.assertEqual(self._say("other")["payee"], MAILER)
        self.assertTrue(self.s.pinned(self.t))

        back = self._say("bank")
        self.assertEqual((back["payee"], back["payee_check"]["state"]),
                         (BANK_NAME, "bank"))
        c = self.s.cells(self.t)
        self.assertEqual((c["name"], c["aside"], c["mid"]),
                         (BANK_NAME, None, self.home))

        self.assertEqual(self._say("other")["payee"], MAILER)
        self.assertEqual(self.s.merchant(self.t), MAILER)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM payee_answers").fetchone()["n"], 1)

    def test_the_store_matcher_takes_the_charge_back(self):
        store_match.run_match(self.conn, STORE)
        stamp = self.s.cells(self.t)["override"]
        self.assertTrue(stamp)
        self._say("other")
        store_match.run_match(self.conn, STORE)
        self.assertIsNone(self.s.cells(self.t)["override"])
        self._say("bank")
        store_match.run_match(self.conn, STORE)
        self.assertEqual(self.s.cells(self.t)["override"], stamp)

    def _category(self):
        return dict(self.conn.execute(
            "SELECT category_primary AS cat, category_source AS src,"
            "       category_override AS override FROM transactions"
            " WHERE id = %s", (self.t,)).fetchone())

    def _teach(self, merchant, category):
        self.conn.execute(
            "INSERT INTO merchant_categories (merchant, category_primary,"
            " source) VALUES (%s, %s, 'user')", (merchant, category))

    def _fed(self, category="GENERAL_MERCHANDISE"):
        self.conn.execute(
            "UPDATE transactions SET category_plaid = %s WHERE id = %s",
            (category, self.t))

    def test_the_chosen_payees_rule_category_leaves_with_the_payee(self):
        self._fed()
        self._teach(MAILER, "GENERAL_SERVICES")
        self._say("other")
        self.assertEqual(self._category()["cat"], "GENERAL_SERVICES")
        self._say("bank")
        self.assertEqual(self._category(),
                         {"cat": "GENERAL_MERCHANDISE", "src": None,
                          "override": None})

    def test_the_banks_payees_own_rule_decides_after_the_change_back(self):
        self._fed()
        self._teach(MAILER, "GENERAL_SERVICES")
        self._teach(BANK_NAME, "ENTERTAINMENT")
        self._say("other")
        self.assertEqual(self._category()["cat"], "GENERAL_SERVICES")
        self._say("bank")
        got = self._category()
        self.assertEqual((got["cat"], got["src"]),
                         ("ENTERTAINMENT", "rule_user"))

    def test_a_category_the_person_set_on_the_charge_stays_through_both(self):
        self._fed()
        self._teach(MAILER, "GENERAL_SERVICES")
        self.conn.execute(
            "UPDATE transactions SET category_override = 'Office',"
            " override_source = 'user' WHERE id = %s", (self.t,))
        self._say("other")
        self._say("bank")
        self.assertEqual(self._category()["override"], "Office")
        self.assertEqual(self.s.cells(self.t)["source"], "user")

    def test_a_charge_the_feed_gave_no_category_keeps_the_rules_source(self):
        self._teach(MAILER, "GENERAL_SERVICES")
        self._say("other")
        self._say("bank")
        got = self._category()
        self.assertEqual((got["cat"], got["src"]),
                         ("GENERAL_SERVICES", "rule_user"))

    def test_an_mx_charge_gets_back_the_category_mx_named(self):
        # MX's own category lives only in the names raw keeps
        tid = "mx:TRN-7"
        self.conn.execute(
            "UPDATE transactions SET id = %s, category_primary ="
            " 'GENERAL_MERCHANDISE', category_source = 'import', raw = raw ||"
            " '{\"category\": \"Clothing\","
            " \"top_level_category\": \"Shopping\"}'::jsonb WHERE id = %s",
            (tid, self.t))
        self.t = tid
        self.s.answer(tid)
        self._teach(MAILER, "GENERAL_SERVICES")
        payee_check.apply(self.conn, [tid])
        llm_categorize.apply(self.conn)
        self.assertEqual(self._category()["cat"], "GENERAL_SERVICES")
        self.s.answer(tid, verdict="bank")
        payee_check.apply(self.conn, [tid])
        self.assertEqual(self._category(),
                         {"cat": "GENERAL_MERCHANDISE", "src": "import",
                          "override": None})

    def test_a_category_no_merchant_rule_wrote_is_left_as_it_is(self):
        self._fed()
        self.conn.execute(
            "UPDATE transactions SET category_primary = 'TRAVEL',"
            " category_source = 'mcc' WHERE id = %s", (self.t,))
        self._say("other")
        self._say("bank")
        got = self._category()
        self.assertEqual((got["cat"], got["src"]), ("TRAVEL", "mcc"))

    def test_a_changed_answer_is_shown_without_asking_again(self):
        self._say("other")
        self._say("bank")
        st = shown(self.client, self.t)
        self.assertEqual((st["state"], st["bank_payee"], st["offered_payee"]),
                         ("bank", BANK_NAME, MAILER))


if __name__ == "__main__":
    unittest.main()
