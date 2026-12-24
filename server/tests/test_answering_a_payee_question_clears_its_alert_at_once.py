"""Answering "which payee is this?" clears that charge's alert in the same
request. The alert log is otherwise a snapshot the Today build writes, so
the Alerts page and the bell's count would go on asking a question that
has been answered until someone opened Today.

Only that charge's line is cleared: another open question keeps its alert.
The clearance is ordered like a snapshot's, so a Today build that read the
ledger before the answer and writes after it does not light the line back
up, while a later build that asks about the charge again does
(specs/payee-answers.md, "Where it shows").
"""
import datetime as dt
import unittest

from oikonome.engine import alerts
from oikonome.web import report

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop


def _line(day: dt.date, amount: float) -> str:
    return (f"A ${amount:,.2f} charge on {day:%m/%d} is filed under "
            f"{BANK_NAME}. While pending it said {MAILER}. Which is it?")


class AnsweredPayeeAlertTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.today = dt.date.today()
        self.day_a = self.today - dt.timedelta(days=4)
        self.day_b = self.today - dt.timedelta(days=9)
        self.a = self.s.misfiled(1, day=self.day_a.isoformat(), amount=17.35)
        self.b = self.s.misfiled(2, day=self.day_b.isoformat(), amount=22.60)
        self.line_a = _line(self.day_a, 17.35)
        self.line_b = _line(self.day_b, 22.60)
        # a Today build as it stood before anyone answered: what it read,
        # and when it began reading
        self.read_at = dt.datetime.now(dt.timezone.utc)
        d = report.gather(self.conn, self.today)
        self.before = [a for a in d["alerts"] if a["kind"] == "payee"]
        self.assertEqual(sorted(a["message"] for a in self.before),
                         sorted([self.line_a, self.line_b]))

    def _active(self):
        return {r["message"]: r["active"]
                for r in alerts.history_lines(self.conn)
                if r["kind"] == "payee"}

    def _rows(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM alerts_log ORDER BY id").fetchall()]

    def _answer(self, verdict="other"):
        r = say(self.client, self.a, verdict, shown(self.client, self.a)["fp"])
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_answered_charges_alert_is_cleared_and_the_other_stays(self):
        self.assertEqual(self._active(), {self.line_a: 1, self.line_b: 1})
        self.assertTrue(self._answer()["changed"])
        self.assertEqual(self._active(), {self.line_a: 0, self.line_b: 1})
        # the door every client reads
        got = {a["message"]: a["active"]
               for a in self.client.get("/api/alerts/history").json()["alerts"]
               if a["kind"] == "payee"}
        self.assertEqual(got, {self.line_a: 0, self.line_b: 1})

    def test_keeping_the_banks_payee_clears_it_too(self):
        self._answer("bank")
        self.assertEqual(self._active(), {self.line_a: 0, self.line_b: 1})

    def test_the_same_answer_again_writes_nothing_to_the_log(self):
        fp = shown(self.client, self.a)["fp"]
        say(self.client, self.a, "other", fp)
        first = self._rows()
        r = say(self.client, self.a, "other", fp)
        self.assertEqual((r.status_code, r.json()["changed"]), (200, False))
        self.assertEqual(self._rows(), first)
        self.assertEqual(self._active(), {self.line_a: 0, self.line_b: 1})

    def test_a_build_that_read_before_the_answer_cannot_raise_it_back(self):
        self._answer()
        alerts.log(self.conn, self.before, self.today, as_of=self.read_at)
        self.assertEqual(self._active(), {self.line_a: 0, self.line_b: 1})

    def test_a_later_build_that_asks_again_raises_it_again(self):
        self._answer()
        self.assertEqual(self._active()[self.line_a], 0)
        # the answer lapsed and the charge is asked about again: a build
        # that reads after the answer carries the line once more
        alerts.log(self.conn, self.before, self.today)
        self.assertEqual(self._active(), {self.line_a: 1, self.line_b: 1})


if __name__ == "__main__":
    unittest.main()
