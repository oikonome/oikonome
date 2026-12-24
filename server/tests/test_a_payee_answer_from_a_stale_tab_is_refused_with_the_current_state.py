"""The answer door judges the charge again under the household's identity
lock and compares what the client read (`fp`) with what is true now. A tab
that read something else is told so, with the current state, and nothing
is written. A client can only accept or refuse the server's offer: it
never names a payee (specs/payee-answers.md, "Answering").
"""
import unittest

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop
from .util import write_config


class StaleTabTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.t,))

    def _answers(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT txn_id, verdict, payee_key, rule, answered_at"
            "  FROM payee_answers").fetchall()]

    def test_the_opened_charge_carries_the_question(self):
        st = shown(self.client, self.t)
        self.assertEqual(
            (st["state"], st["rule"], st["bank_payee"], st["offered_payee"]),
            ("ask", "hold", BANK_NAME, MAILER))
        self.assertNotIn("offered_key", st)
        rows = self.client.get("/api/transactions",
                               params={"q": "FABRIKAM"}).json()["rows"]
        self.assertEqual([r["payee_check"]["state"] for r in rows
                          if r["id"] == self.t], ["ask"])

    def test_a_fingerprint_the_server_never_issued_is_refused(self):
        r = say(self.client, self.t, "other", "0" * 16)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["payee_check"]["state"], "ask")
        self.assertEqual(r.json()["payee_check"]["fp"],
                         shown(self.client, self.t)["fp"])
        self.assertEqual(self._answers(), [])
        self.assertFalse(self.s.pinned(self.t))

    def test_a_tab_opened_before_another_answer_cannot_overturn_it(self):
        old = shown(self.client, self.t)["fp"]
        self.assertEqual(say(self.client, self.t, "other", old).status_code,
                         200)
        before = self._answers()
        r = say(self.client, self.t, "bank", old)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(r.json()["payee_check"]["state"], "other")
        self.assertEqual(self._answers(), before)
        self.assertEqual(self.s.merchant(self.t), MAILER)

    def test_the_client_cannot_name_a_payee(self):
        fp = shown(self.client, self.t)["fp"]
        r = self.client.post(
            f"/api/transactions/{self.t}/payee-answer",
            json={"verdict": "other", "fp": fp, "payee_key": "Tailspin Post",
                  "offered_key": "Tailspin Post"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._answers()[0]["payee_key"], MAILER)

    def test_a_verdict_that_is_neither_answer_is_refused(self):
        fp = shown(self.client, self.t)["fp"]
        for body in ({"verdict": "someone-else", "fp": fp},
                     {"verdict": "other"}, {"fp": fp}):
            r = self.client.post(
                f"/api/transactions/{self.t}/payee-answer", json=body)
            self.assertEqual(r.status_code, 400, (body, r.text))
        self.assertEqual(self._answers(), [])

    def test_a_pending_or_removed_charge_is_refused(self):
        fp = shown(self.client, self.t)["fp"]
        self.conn.execute(
            "UPDATE transactions SET pending = 1 WHERE id = %s", (self.t,))
        self.assertEqual(say(self.client, self.t, "other", fp).status_code,
                         400)
        self.conn.execute(
            "UPDATE transactions SET pending = 0, removed = 1 WHERE id = %s",
            (self.t,))
        self.assertEqual(say(self.client, self.t, "other", fp).status_code,
                         404)
        self.assertEqual(say(self.client, "no-such-row", "other",
                             fp).status_code, 404)
        self.assertEqual(self._answers(), [])

    def test_a_charge_nobody_is_asked_about_is_refused(self):
        self.assertIsNone(shown(self.client, "own0"))
        r = say(self.client, "own0", "other", "0" * 16)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIsNone(r.json()["payee_check"])
        self.assertEqual(self._answers(), [])

    def test_a_question_silenced_since_the_tab_opened_is_cleared_from_it(self):
        # two members hold one list open: one says "the bank is right" on
        # two charges, which ends the question on the third
        a, b = (self.s.misfiled(n, day=f"2026-{8 + n:02d}-16",
                                amount=19.0 + n) for n in (2, 3))
        fp = shown(self.client, self.t)["fp"]
        for t in (a, b):
            self.s.answer(t, "bank")
        before = self._answers()
        self.assertIsNone(shown(self.client, self.t))
        for verdict in ("other", "bank"):
            r = say(self.client, self.t, verdict, fp)
            self.assertEqual(r.status_code, 409, r.text)
            # the clients take the question off the row on exactly this
            self.assertIn("payee_check", r.json())
            self.assertIsNone(r.json()["payee_check"])
        self.assertEqual(self._answers(), before)
        self.assertFalse(self.s.pinned(self.t))

    def test_a_household_with_the_questions_off_cannot_answer(self):
        fp = shown(self.client, self.t)["fp"]
        write_config(self.conn, payee_questions="off")
        self.assertIsNone(shown(self.client, self.t))
        r = say(self.client, self.t, "other", fp)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._answers(), [])


if __name__ == "__main__":
    unittest.main()
