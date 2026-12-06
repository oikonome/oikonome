"""A tab that loaded the paycheck list before the current keying posts a
key of the first keying; the door refuses it and changes nothing
(specs/w2-wages.md, "Stale tabs and older servers").

One first-keying key may now be two streams, so which current series it
meant cannot be told from it. Answering it anyway could put the answer on
pay the person was not shown, so the person is asked to reload the list
and answer the rows it shows now.
"""
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget, paychecks

from .test_a_paycheck_answer_covers_the_deposits_it_was_given_for import (
    STABLE, STABLE_DAYS, VARIANT_DAYS, _variant)
from .test_this_years_paychecks_close_the_wage_base import PAYER, TODAY
from .util import _ensure_db, add_txn, seed_accounts

OLD_STABLE = paychecks.series_key(PAYER, "chk",
                                  paychecks.series_words(STABLE))


class _Door(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        try:
            from oikonome.web import security
            security._limiter._hits.clear()
        except Exception:
            pass
        cls.c = TestClient(appmod.app)
        r = cls.c.post("/api/signup", data={
            "email": f"stale-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        assert r.status_code == 200, r.text
        cls.tid = cls.c.get("/api/me").json()["tenant_id"]

    def setUp(self):
        self.conn = tenancy.tenant_connect(self.tid)
        self.addCleanup(self.conn.close)
        self.conn.execute("DELETE FROM transactions")
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(paychecks.SS_KEY, None)
        seed_accounts(self.conn)
        self._n = 0
        patch = mock.patch("oikonome.web.api_business._today",
                           return_value=TODAY)
        patch.start()
        self.addCleanup(patch.stop)

    def _pay(self, day, name, amount=12_000.0):
        self._n += 1
        add_txn(self.conn, day, -amount, name, account="chk",
                primary="INCOME", detailed="INCOME_WAGES", merchant=PAYER,
                txn_id=f"stale{self._n}")

    def _listed(self):
        return paychecks.received(self.conn, "spouse", 2026, TODAY)["listed"]

    def _stored(self):
        return paychecks.ss_stored(budget.load_config(self.conn))

    def _post(self, key, answer):
        r = self.c.post("/api/business/paycheck-series",
                        json={"key": key, "answer": answer})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class AStaleTabIsAskedToReloadTests(_Door):
    def _raw_post(self, body):
        return self.c.post("/api/business/paycheck-series", json=body)

    def test_a_first_keying_key_is_refused_and_nothing_changes(self):
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        with budget.config_txn(self.conn) as cfg:
            cfg[paychecks.SS_KEY] = {OLD_STABLE: "spouse"}
        r = self._raw_post({"key": OLD_STABLE, "answer": "primary"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("this list changed", r.json()["detail"])
        self.assertIn("reload", r.json()["detail"])
        self.assertEqual(self._stored(), {OLD_STABLE: "spouse"})
        r = self._raw_post({"key": OLD_STABLE, "answer": "none"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._stored(), {OLD_STABLE: "spouse"})
        # the list as shown now answers as before
        (row,) = self._listed()
        self.assertEqual(row["answer"], "spouse")
        self.assertEqual(self._post(row["key"], "primary")["answer"],
                         "primary")

    def test_a_grouped_row_naming_first_keying_members_is_refused(self):
        for d in STABLE_DAYS:
            self._pay(d, STABLE)
        for i in range(5):
            self._pay(VARIANT_DAYS[i], _variant(STABLE, i))
        (fold,) = self._listed()
        r = self._raw_post({"key": fold["key"], "answer": "spouse",
                            "members": fold["members"] + [OLD_STABLE]})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("this list changed", r.json()["detail"])
        self.assertEqual(self._stored(), {})
        r = self._raw_post({"key": fold["key"], "answer": "spouse",
                            "members": fold["members"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(paychecks.resolved(
            self._stored(), paychecks.series_members(self.conn, 2026, TODAY)),
            {m: "spouse" for m in fold["members"]})


if __name__ == "__main__":
    unittest.main()
