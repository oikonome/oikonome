"""Two people answer the same question at the same moment, differently.
The door takes the household's identity lock before it reads, so the
second one judges the charge after the first has answered: one answer is
stored, the other tab is told the charge changed, and the row agrees with
the answer that stands (specs/payee-answers.md, "Answering").
"""
import threading
import unittest

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop


class TwoAnswersAtOnceTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.t,))

    def _race(self, verdicts):
        fp = shown(self.client, self.t)["fp"]
        gate = threading.Barrier(len(verdicts))
        got = {}

        def go(n, verdict):
            gate.wait(10)
            got[n] = say(self.client, self.t, verdict, fp)

        threads = [threading.Thread(target=go, args=(n, v))
                   for n, v in enumerate(verdicts)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)
        return [got[n] for n in range(len(verdicts))]

    def test_opposite_answers_leave_one(self):
        for _ in range(3):
            self.conn.execute("DELETE FROM payee_answers")
            from oikonome.engine import payee_check
            payee_check.apply(self.conn)
            replies = self._race(["other", "bank"])
            codes = sorted(r.status_code for r in replies)
            self.assertEqual(codes, [200, 409], [r.text for r in replies])
            rows = self.conn.execute(
                "SELECT verdict FROM payee_answers").fetchall()
            self.assertEqual(len(rows), 1)
            won = rows[0]["verdict"]
            lost = next(r for r in replies if r.status_code == 409)
            self.assertEqual(lost.json()["payee_check"]["state"], won)
            self.assertEqual(self.s.merchant(self.t),
                             MAILER if won == "other" else BANK_NAME)
            self.assertEqual(self.s.pinned(self.t), won == "other")

    def test_the_same_answer_twice_is_one_answer(self):
        replies = self._race(["other", "other"])
        self.assertEqual([r.status_code for r in replies], [200, 200])
        self.assertEqual(sorted(r.json()["changed"] for r in replies),
                         [False, True])
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM payee_answers").fetchone()["n"], 1)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM activity_log"
            " WHERE action LIKE 'payee_%%'").fetchone()["n"], 1)


if __name__ == "__main__":
    unittest.main()
