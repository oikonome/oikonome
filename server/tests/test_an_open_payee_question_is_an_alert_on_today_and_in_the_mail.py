"""An open "which payee is this?" is one alert: on Today, in the alert
list and in the daily mail's closing section, with a link that opens
Transactions on the charge. It is gone once the charge is answered, and
only the newest three are raised, while every asked charge still shows
its question when opened (specs/payee-answers.md, "Where it shows").
"""
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import alerts, payee_check
from oikonome.notify import mailact
from oikonome.web import report

from .payee_fixtures import BANK_NAME, MAILER, TODAY, Shop
from .util import TEST_DB, _admin_dsn, make_db, write_config

HOLD_SAYS = (f"A $19.90 charge on 11/16 is filed under {BANK_NAME}. "
             f"While pending it said {MAILER}. Which is it?")


class PayeeAlertTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)

    def _payee_alerts(self):
        d = report.gather(self.conn, TODAY)
        return d, [a for a in d["alerts"] if a["kind"] == "payee"]

    def test_the_question_is_one_alert_that_opens_the_charge(self):
        _d, got = self._payee_alerts()
        self.assertEqual(len(got), 1, got)
        a = got[0]
        self.assertEqual((a["message"], a["severity"]), (HOLD_SAYS, "info"))
        self.assertEqual(
            a["link"], "/transactions?q=Fabrikam"
                       "&date_from=2026-11-16&date_to=2026-11-16")
        # a history row, which stores no link, opens the same place
        self.assertEqual(alerts.link_for("payee", a["message"], on=TODAY),
                         a["link"])

    def test_a_charge_with_no_hold_says_what_the_household_said_before(self):
        self.s.pin(self.t)
        self.s.fabrikam("b1", "2026-11-18", 24.05)
        self.s.resolve()
        _d, got = self._payee_alerts()
        self.assertEqual([a["message"] for a in got], [
            f"A $24.05 charge on 11/18 is filed under {BANK_NAME}. "
            f"An earlier charge like it was {MAILER}. Which is it?"])

    def test_the_mail_closes_with_the_same_sentence_and_link(self):
        tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        email = f"owner-{uuid.uuid4().hex[:6]}@example.dev"
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash, role,"
                " verified_at) VALUES (%s,%s,'h','owner',now())", (tid, email))
        finally:
            admin.close()
        d, _got = self._payee_alerts()
        acts = mailact.gather(self.conn, d)
        self.assertIn(HOLD_SAYS, [a["message"] for a in acts["alerts"]])
        plain, _html = mailact.render(acts, tid, email)
        self.assertIn(HOLD_SAYS, plain)

    def test_it_is_gone_once_answered_either_way(self):
        for verdict in ("other", "bank"):
            with self.subTest(verdict=verdict):
                self.conn.execute("DELETE FROM payee_answers")
                payee_check.apply(self.conn)
                self.assertEqual(len(self._payee_alerts()[1]), 1)
                self.s.answer(self.t, verdict)
                payee_check.apply(self.conn)
                self.assertEqual(self._payee_alerts()[1], [])

    def test_only_the_newest_three_are_raised(self):
        for n, day in ((2, "2026-11-10"), (3, "2026-10-16"),
                       (4, "2026-09-16")):
            self.s.misfiled(n, day=day, amount=19.90 + n)
        _d, got = self._payee_alerts()
        self.assertEqual(len(got), payee_check.ALERT_CAP)
        self.assertEqual(len(got), 3)
        self.assertEqual(
            [a["message"].split(" charge on ")[1][:5] for a in got],
            ["11/16", "11/10", "10/16"])
        # the fourth has no alert and still shows its question when opened
        st = payee_check.state(self.conn, ["s4"], today=TODAY)["s4"]
        self.assertEqual(st["state"], "ask")

    def test_a_household_with_the_questions_off_gets_no_alert(self):
        write_config(self.conn, payee_questions="off")
        self.assertEqual(self._payee_alerts()[1], [])

    def test_a_past_day_view_raises_none(self):
        d = report.gather(self.conn, TODAY, live=False)
        self.assertEqual([a for a in d["alerts"] if a["kind"] == "payee"], [])

    def test_two_charges_are_two_subjects_in_the_history(self):
        other = HOLD_SAYS.replace("$19.90", "$21.40").replace("11/16", "10/16")
        self.assertNotEqual(alerts.subject("payee", HOLD_SAYS),
                            alerts.subject("payee", other))
        self.assertEqual(alerts.KIND_LINK["payee"], "/transactions")
        self.assertIn("payee", alerts.KIND_LABEL)
        self.assertIn("payee", alerts.KIND_GROUP)


if __name__ == "__main__":
    unittest.main()
