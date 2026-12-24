"""Turning the alert email off is about email only.

With the Alerts box off for every person in the household, a source
failover and a quiet collector still go to the push channels, once each. An
address the provider reports as undeliverable is not a choice: that alert
waits for the mail.
"""
import unittest
import uuid
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import budget, links
from oikonome.jobs import worker
from oikonome.web import report

from .test_failover_alert_mail import _mk_source
from .util import make_db, write_config

SMTP = {"configured": True, "host": "h", "port": 25, "user": "",
        "password": "", "sender": "no-reply@example.dev"}


class AlertPushWithoutEmailTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        self.email = f"o{uuid.uuid4().hex[:8]}@example.dev"
        with tenancy.admin_connect() as a:
            a.execute(
                "INSERT INTO users (tenant_id, email, password_hash, role,"
                " verified_at) VALUES (%s, %s, 'x', 'owner', now())",
                (self.tid, self.email))
        _mk_source(self.conn, "pl-1", "plaid", "pl-disc")
        _mk_source(self.conn, "sf-1", "simplefin-org", "sf-disc")
        links.create(self.conn, ["pl-disc", "sf-disc"])
        self.conn.execute("UPDATE items SET status ="
                          " 'error:ITEM_LOGIN_REQUIRED' WHERE id = 'pl-1'")
        self.conn.execute(
            "INSERT INTO script_heartbeats (source, label, last_push,"
            " expected_hours, alerts) VALUES ('lib', 'Library',"
            " now() - interval '9 days', 24, 1)")

    def _set(self, **cfg):
        with budget.config_txn(self.conn) as live:
            live.update(cfg)

    def _sweeps(self, held=()):
        """How often each alert pushed over two sweeps."""
        from oikonome.notify import delivery
        out = []
        for run in (lambda: worker._alert_failovers(self.conn, self.tid),
                    lambda: worker.script_alert_tenant(self.tid)):
            with mock.patch.object(report, "resolve_smtp",
                                   return_value=SMTP), \
                 mock.patch.object(report, "send_each") as each, \
                 mock.patch.object(delivery, "hold", side_effect=lambda r: (
                     [x for x in r if x not in held],
                     [x for x in r if x in held])), \
                 mock.patch.object(worker, "_push_alert") as push:
                run()
                run()
            each.assert_not_called()
            out.append(push.call_count)
        return out

    def test_the_alerts_box_off_for_everyone_still_pushes_once(self):
        self._set(email_prefs={"alerts": [self.email]})
        self.assertEqual(self._sweeps(), [1, 1])

    def test_all_mail_muted_still_pushes_once(self):
        self._set(email_muted=[self.email])
        self.assertEqual(self._sweeps(), [1, 1])

    def test_a_held_address_waits_for_the_mail(self):
        self.assertEqual(self._sweeps(held=(self.email,)), [0, 0])


if __name__ == "__main__":
    unittest.main()
