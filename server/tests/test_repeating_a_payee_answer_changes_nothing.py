"""Answering is idempotent. The same verdict sent again, from a retry or
from a tab that never saw the first reply, is a 200 that writes nothing:
no new answer, no second line in the activity log, no change to the row
(specs/payee-answers.md, "Answering").
"""
import unittest

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop


class RepeatedAnswerTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.t,))

    def _stored(self):
        return dict(self.conn.execute(
            "SELECT verdict, payee_key, answered_at FROM payee_answers"
            " WHERE txn_id = %s", (self.t,)).fetchone())

    def _logged(self):
        return [r["summary"] for r in self.conn.execute(
            "SELECT summary FROM activity_log WHERE target = %s"
            " ORDER BY at", (self.t,)).fetchall()]

    def test_the_first_answer_is_written_and_says_what_it_did(self):
        fp = shown(self.client, self.t)["fp"]
        r = say(self.client, self.t, "other", fp)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["payee"], MAILER)
        self.assertEqual(
            (body["payee_check"]["state"], body["payee_check"]["offered_payee"],
             body["payee_check"]["bank_payee"]), ("other", MAILER, BANK_NAME))
        self.assertEqual(self._stored()["payee_key"], MAILER)
        log = self._logged()
        self.assertEqual(len(log), 1)
        self.assertIn(MAILER, log[0])
        self.assertIn(BANK_NAME, log[0])

    def test_the_stale_tabs_retry_is_a_200_that_writes_nothing(self):
        fp = shown(self.client, self.t)["fp"]
        say(self.client, self.t, "other", fp)
        first, log = self._stored(), self._logged()
        r = say(self.client, self.t, "other", fp)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["changed"])
        self.assertEqual(r.json()["payee_check"]["state"], "other")
        self.assertEqual(self._stored(), first)
        self.assertEqual(self._logged(), log)

    def test_the_same_verdict_with_the_current_fingerprint_writes_nothing(self):
        say(self.client, self.t, "bank", shown(self.client, self.t)["fp"])
        first, log = self._stored(), self._logged()
        r = say(self.client, self.t, "bank", shown(self.client, self.t)["fp"])
        self.assertEqual((r.status_code, r.json()["changed"]), (200, False))
        self.assertEqual(self._stored(), first)
        self.assertEqual(self._logged(), log)
        self.assertEqual(self.s.merchant(self.t), BANK_NAME)


if __name__ == "__main__":
    unittest.main()
