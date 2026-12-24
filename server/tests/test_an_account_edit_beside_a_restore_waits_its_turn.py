"""An account edited while a restore of the household is running waits its
turn; it never costs the restore.

The restore is one transaction: its rows hold the account they land on, and
the settings are merged at the very end. An account door locks the settings
and then the account. Taken so, the two closed a cycle: the restore had the
account and waited for the settings, the door had the settings and waited for
the account, and Postgres killed the restore after minutes of work. The door
now waits for the household's pairing lock, which a restore holds from its
start, before it locks either."""

import datetime as dt
import unittest
from unittest import mock

from fastapi import HTTPException

from oikonome.db import tenancy
from oikonome.engine import budget, entities
from oikonome.sync import export, restore
from oikonome.web import api_accounts, pages

from . import lock_order_util as lu
from .test_restore_after_link_merges_onto_the_live_account import (
    _account, _fresh_household, _item, _txn)
from .util import make_db


def _archive() -> bytes:
    a = make_db()
    try:
        budget.save_config(a, {"food_monthly": 700})
        _item(a, "tw-item", token="tok-tw")
        _account(a, "tw-acct", "tw-item", "4321")
        for i in range(2):
            _txn(a, f"tw-row-{i}", "tw-acct", dt.date(2026, 4, 2 + i), 18.0,
                 "CORNER BAKERY")
        return export.build_zip(a)
    finally:
        a.close()


class AnAccountEditBesideARestore(unittest.TestCase):
    def setUp(self):
        self.data = _archive()
        self.conn = _fresh_household("restore-account-edit")
        self.addCleanup(self.conn.close)
        self.tid = lu.tenant_of(self.conn)
        # the household holds the account already, and lacks a row of it
        self.assertNotIn("error", restore.restore_zip(self.conn, self.data))
        self.conn.execute("DELETE FROM transactions WHERE id = 'tw-row-1'")
        self.ent = entities.create_entity(
            self.conn, name="Example Workshop LLC", 
            structure="single_member_llc")["id"]

    def _beside_a_restore(self, edit):
        gate = lu.Gate()
        before = lu.deadlocks()
        with mock.patch.object(restore, "_settle_settings",
                               gate.before(restore._settle_settings)):
            a = lu.Side(self.tid,
                        lambda c: restore.restore_zip(c, self.data))
            a.start()
            self.assertTrue(gate.reached.wait(30))    # its rows landed
            b = lu.Side(self.tid, edit)
            b.start()
            self.assertTrue(lu.waits_on_a_lock(b.pid, timeout=10))
            gate.go.set()
            self.assertTrue(a.finish(60))
            self.assertTrue(b.finish(60))
        self.assertIsNone(a.error)
        self.assertNotIn("error", a.result)
        self.assertIsNone(b.error)
        self.assertEqual(lu.deadlocks_since(before, settle=2.0), 0)
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM transactions WHERE id = 'tw-row-1'").fetchone())
        return b.result

    def _door(self, handler, **kw):
        """The web door `handler`, on the side's own connection."""
        def call(c):
            user = {"tenant_id": self.tid, "id": None, "email": "o@x.dev",
                    "role": "owner"}
            held = mock.Mock(wraps=c)
            held.close = lambda: None
            with mock.patch.object(api_accounts, "_conn",
                                   lambda u: held), \
                    mock.patch.object(pages.tenancy, "tenant_connect",
                                      lambda t: held), \
                    mock.patch.object(api_accounts._activity, "record"):
                return handler(user=user, **kw)
        return call

    def test_excluding_an_account(self):
        from oikonome.web.fields import Fields
        out = self._beside_a_restore(self._door(
            lambda **kw: api_accounts.accounts_exclude_api(**kw),
            body=Fields({"account_id": "tw-acct", "excluded": True})))
        self.assertTrue(out["excluded"])
        self.assertEqual(
            budget.load_config(self.conn)["excluded_accounts"], ["tw-acct"])

    def test_reclassifying_an_account(self):
        from oikonome.web.fields import Fields
        self._beside_a_restore(self._door(
            lambda **kw: api_accounts.accounts_classify_api(**kw),
            body=Fields({"account_id": "tw-acct",
                         "kind": "depository/savings"})))
        self.assertEqual(self.conn.execute(
            "SELECT subtype FROM accounts WHERE id = 'tw-acct'"
        ).fetchone()["subtype"], "savings")

    def test_assigning_an_account_to_a_business(self):
        self.assertTrue(self._beside_a_restore(
            lambda c: entities.assign_account(c, "tw-acct", self.ent)))

    def test_a_long_restore_answers_the_edit_busy(self):
        """The door gives up after its bound, holding nothing, instead of
        queueing every other settings save behind itself."""
        from psycopg.errors import LockNotAvailable

        from oikonome.sync import reanchor
        holder = tenancy.tenant_connect(self.tid)
        self.addCleanup(holder.close)
        with holder.transaction():
            reanchor.hold_pairing_lock(holder)
            real = reanchor.bounded_lock_wait
            with mock.patch.object(reanchor, "bounded_lock_wait",
                                   lambda c: real(c, 100)):
                with self.assertRaises(LockNotAvailable):
                    entities.assign_account(self.conn, "tw-acct", self.ent)
            with budget.config_txn(self.conn) as cfg:     # nobody holds it
                cfg["food_monthly"] = 650

    def test_a_missing_account_is_still_not_found(self):
        from oikonome.web.fields import Fields
        with self.assertRaises(HTTPException) as cm:
            self._door(lambda **kw: api_accounts.accounts_exclude_api(**kw), body=Fields(
                {"account_id": "nope"}))(self.conn)
        self.assertEqual(cm.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
