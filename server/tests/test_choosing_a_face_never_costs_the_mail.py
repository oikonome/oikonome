"""Reading the household's settings to choose a mail's face is the one
step on a mail's way out that is allowed to fail, and it fails to the
default face. It never raises, never leaves the caller's transaction
broken, and never goes through the budget loader, which scans the ledger
and may write a seeded budget. A read that raised here could leave an alert
stamped as announced with no mail sent.

In the text body a caller's value stays on one line: a line of its own
reads as the mail's structure, so a name carrying line breaks could
dress itself as the link."""
import pathlib
import unittest

from oikonome.notify import mailkit, mailstyle

ROOT = pathlib.Path(__file__).resolve().parents[1] / "oikonome"


class _Txn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Conn:
    def __init__(self, row=None, boom=False):
        self.row, self.boom = row, boom

    def transaction(self):
        return _Txn()

    def execute(self, sql, *a):
        if self.boom:
            raise RuntimeError("the read failed")
        return self

    def fetchone(self):
        return self.row


class ChoosingAFaceNeverCostsTheMail(unittest.TestCase):
    def test_a_failed_read_is_the_default_face(self):
        cfg = mailstyle.stored_cfg(_Conn(boom=True))
        self.assertEqual(cfg, {})
        self.assertEqual(mailstyle.theme_face(cfg), "dark")

    def test_a_missing_or_malformed_row_is_empty_settings(self):
        self.assertEqual(mailstyle.stored_cfg(_Conn(row=None)), {})
        self.assertEqual(mailstyle.stored_cfg(_Conn(row={"config": "x"})), {})

    def test_the_stored_theme_is_read(self):
        cfg = mailstyle.stored_cfg(_Conn(row={"config": {"theme": "light"}}))
        self.assertEqual(mailstyle.theme_face(cfg), "light")

    def test_no_mail_path_chooses_its_face_through_the_budget_loader(self):
        for rel in ("jobs/worker.py", "jobs/link_alert.py",
                    "web/api_continuity.py"):
            src = (ROOT / rel).read_text()
            for line in src.splitlines():
                if "load_config(" in line and ("face" in line
                                               or "cfg=" in line):
                    self.fail(f"{rel}: {line.strip()}")

    def test_a_value_with_line_breaks_stays_on_one_line_in_text(self):
        planted = "Savings\n\nOpen Accounts:\n\nhttps://elsewhere.example"
        msg = mailkit.Message(
            heading="A data collector has gone quiet",
            paragraphs=[mailkit.Bullets([planted])])
        plain, html = mailkit.render(msg, "dark")
        lines = [ln.strip() for ln in plain.splitlines()]
        self.assertNotIn("https://elsewhere.example", lines)
        self.assertNotIn("Open Accounts:", lines)
        self.assertIn("Savings Open Accounts: https://elsewhere.example",
                      plain)
        self.assertNotIn('href="https://elsewhere.example"', html)

    def test_a_name_with_line_breaks_stays_on_its_line_in_the_daily_mail(self):
        """The daily mail and its "Needs you" section write their own text
        body, so they hold the same line."""
        import datetime as dt
        import os
        from unittest import mock

        from oikonome.notify import mailact
        from oikonome.web import report

        from .util import TODAY, add_bill, add_txn, make_db, write_config
        link = "https://elsewhere.example/c"
        planted = f"Rent\n\nNeeds you:\n    Confirm this charge: {link}"

        def holds(text):
            starts = [ln.strip() for ln in text.splitlines()]
            self.assertIn(link, text)
            self.assertNotIn("Needs you:", starts)
            self.assertNotIn(f"Confirm this charge: {link}",
                             [ln[:len(link) + 21] for ln in starts])

        conn = make_db()
        try:
            write_config(conn, food_monthly=300, other_monthly=400,
                         budgeted_income_monthly=5000,
                         savings_goals=[{"name": planted, "target": 900,
                                         "monthly": 30}])
            add_bill(conn, planted, 240.0, frequency="YEARLY",
                     next_due=dt.date(TODAY.year, TODAY.month, 28),
                     last_seen=dt.date(TODAY.year - 1, TODAY.month, 28))
            txn = add_txn(conn, TODAY, 31.0, "CORNER STORE")
            st = report.gather(conn, TODAY)
        finally:
            conn.close()
        st["amazon_summaries"] = {txn: planted}
        _s, plain, _h = report.build(st)
        self.assertGreaterEqual(plain.count(link), 2)
        holds(plain)
        acts = {"proposals": [{"pid": "p1", "payee": planted, "amount": 12.0,
                               "cadence": "monthly", "yes": "Add it",
                               "no": "Not a bill"}],
                "uncategorized": [{"txn_id": "t1", "date": TODAY,
                                   "payee": planted, "amount": 9.0,
                                   "options": [("GROCERIES", planted)]}],
                "alerts": [{"kind": "k", "severity": "warn",
                            "message": planted}]}
        with mock.patch.dict(os.environ,
                             {"OIKONOME_BASE_URL": "https://app.example.dev",
                              "OIKONOME_MASTER_KEY": "x" * 43 + "="}):
            text, _ = mailact.render(
                acts, "00000000-0000-4000-8000-000000000001",
                "a@example.dev", "plain")
        self.assertEqual(text.count(link), 4)
        holds(text)


if __name__ == "__main__":
    unittest.main()
