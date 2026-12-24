"""A household setting, `payee_questions`, turns the questions off. It has
no control in Settings and absent means on; an operator sets it for a
household. With it off nothing is asked, while answers already stored
still apply and still show. The key is an instance's policy, not the
household's data: an export and a restore drop it, and saving Settings
keeps it (specs/payee-answers.md, "The household setting").
"""
import csv
import io
import json
import unittest
import uuid
import zipfile

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget, payee_check
from oikonome.sync import export, restore

from .payee_fixtures import MAILER, TODAY, Shop
from .util import _ensure_db, make_db, seed_accounts, write_config


def _settings_zip(cfg: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        s = io.StringIO()
        w = csv.DictWriter(s, fieldnames=["config"])
        w.writeheader()
        w.writerow({"config": json.dumps(cfg)})
        z.writestr("tenant_settings.csv", s.getvalue())
    return buf.getvalue()


class QuestionsOffTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.answered = self.s.misfiled(1, day="2026-10-16", amount=21.40)
        self.s.pin(self.answered)
        self.open = self.s.misfiled(2, day="2026-11-16", amount=19.90)

    def test_absent_means_on(self):
        write_config(self.conn)
        self.assertEqual(
            [q["txn_id"] for q in payee_check.asks(self.conn, TODAY)],
            [self.open])

    def test_off_asks_nothing(self):
        write_config(self.conn, payee_questions="off")
        self.assertEqual(payee_check.asks(self.conn, TODAY), [])
        self.assertEqual(
            payee_check.asks(self.conn, TODAY, txn_ids=[self.open]), [])
        st = payee_check.state(self.conn, [self.open, self.answered],
                               today=TODAY)
        self.assertIsNone(st[self.open])

    def test_off_still_shows_and_applies_the_answers_it_holds(self):
        write_config(self.conn, payee_questions="off")
        st = payee_check.state(self.conn, [self.answered], today=TODAY)
        self.assertEqual((st[self.answered]["state"],
                          st[self.answered]["offered_payee"]),
                         ("other", MAILER))
        # nothing to answer with: the answer shows and cannot be changed
        self.assertIsNone(st[self.answered]["fp"])
        self.conn.execute(
            "UPDATE transactions SET merchant_name = merchant_name_set_aside,"
            " merchant_name_set_aside = NULL WHERE id = %s", (self.answered,))
        self.assertEqual(payee_check.apply(self.conn)["pinned"], 1)
        self.assertEqual(self.s.merchant(self.answered), MAILER)

    def test_an_export_drops_the_key(self):
        write_config(self.conn, payee_questions="off")
        z = zipfile.ZipFile(io.BytesIO(export.build_zip(self.conn)))
        self.assertNotIn(b"payee_questions", z.read("tenant_settings.csv"))

    def test_a_restore_does_not_bring_the_key_in(self):
        write_config(self.conn)
        restore.restore_zip(self.conn, _settings_zip(
            {"food_monthly": 900, "payee_questions": "off"}))
        cfg = budget.load_config(self.conn)
        self.assertEqual(cfg["food_monthly"], 900)
        self.assertNotIn("payee_questions", cfg)


class SettingsSaveKeepsTheKeyTests(unittest.TestCase):
    def test_saving_settings_keeps_a_key_the_page_does_not_know(self):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        client = TestClient(appmod.app)
        client.post("/api/signup", data={
            "email": f"payee-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        self.addCleanup(conn.close)
        seed_accounts(conn)
        write_config(conn, payee_questions="off")
        r = client.post("/api/settings", json={"food_monthly": 880})
        self.assertEqual(r.status_code, 200, r.text)
        cfg = budget.load_config(conn)
        self.assertEqual(cfg["food_monthly"], 880)
        self.assertEqual(cfg["payee_questions"], "off")
        # and the page is never shown it
        self.assertNotIn("payee_questions", client.get("/api/settings").text)


if __name__ == "__main__":
    unittest.main()
