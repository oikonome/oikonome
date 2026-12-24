"""Once a charge is another payee's, that payee's category rule decides
its category, by the guard every rule already passes: the store's stamp is
cleared with the answer, and a rule the household taught applies
(specs/payee-answers.md, "What follows the answer").
"""
import dataclasses
import re
import unittest

from oikonome.engine import store_match

from .payee_fixtures import MAILER, say, shown, signed_in_shop

STORE = dataclasses.replace(store_match.AMAZON,
                            name_re=re.compile(r"fabrikam", re.IGNORECASE))


class CategoryFollowsThePayeeTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.t,))
        self.conn.execute(
            "INSERT INTO merchant_categories (merchant, category_primary,"
            " source) VALUES (%s, 'GENERAL_SERVICES', 'user')", (MAILER,))
        store_match.run_match(self.conn, STORE)

    def _category(self):
        return dict(self.conn.execute(
            "SELECT category_primary AS cat, category_override AS override,"
            "       override_source AS source FROM transactions WHERE id = %s",
            (self.t,)).fetchone())

    def test_the_answer_clears_the_stamp_and_applies_the_payees_rule(self):
        before = self._category()
        self.assertEqual(before["source"], "amazon")
        self.assertEqual(before["cat"], "GENERAL_MERCHANDISE")
        r = say(self.client, self.t, "other", shown(self.client, self.t)["fp"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._category(),
                         {"cat": "GENERAL_SERVICES", "override": None,
                          "source": None})

    def test_a_category_the_person_set_on_the_charge_is_kept(self):
        self.conn.execute(
            "UPDATE transactions SET category_override = 'Office',"
            " override_source = 'user' WHERE id = %s", (self.t,))
        say(self.client, self.t, "other", shown(self.client, self.t)["fp"])
        got = self._category()
        self.assertEqual((got["override"], got["source"]), ("Office", "user"))


if __name__ == "__main__":
    unittest.main()
