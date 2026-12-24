"""A SimpleFIN token or a Coinbase key the provider refuses is a connection
only its owner can repair, so it raises the same alert as a bank login that
expired. A bridge or an exchange that is merely down does not."""

import datetime as dt
import functools
import unittest
from unittest import mock

import httpx

from oikonome.db import crypto
from oikonome.engine import links
from oikonome.jobs import link_alert, worker
from oikonome.sync import coinbase, simplefin

from .test_coinbase import KEY_NAME, _PEM
from .util import accept_recipient_invite, make_db, write_config


def _answers(code: int):
    return httpx.MockTransport(
        lambda request: httpx.Response(code, text="refused"))


class RefusedKeyTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, email_recipients=["me@x.dev"])
        self.tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        accept_recipient_invite(self.tid, "me@x.dev")

    def _sweep(self, code: int):
        """One worker sweep with the provider answering `code`; the subject
        and text of the mail it sent, or None."""
        t = _answers(code)
        with mock.patch.object(worker.simplefin, "sync", functools.partial(
                simplefin.sync, transport=t)), \
             mock.patch.object(coinbase, "sync", functools.partial(
                 coinbase.sync, transport=t)), \
             mock.patch.object(coinbase.time, "sleep"), \
             mock.patch("oikonome.web.report.send") as send, \
             mock.patch("oikonome.notify.push.send_tenant"), \
             mock.patch("oikonome.notify.push_native.send_tenant"):
            worker.sync_tenant(self.tid)
        return ("\n".join(send.call_args.args[:2]) if send.called
                else None)

    def _status(self, item):
        return self.conn.execute("SELECT status FROM items WHERE id=%s",
                                 (item,)).fetchone()["status"]

    def _bridge(self):
        self.conn.execute(
            "INSERT INTO items (id, aggregator, institution_name, "
            "access_token, status) VALUES ('sfin-demo', 'simplefin', "
            "'Sample Bridge', %s, 'ok'), ('sfin-demo:bank', "
            "'simplefin-org', 'Sample Bank', NULL, 'ok')",
            (crypto.encrypt(self.conn, "https://u:p@bridge.test/simplefin"),))

    def test_a_revoked_simplefin_token(self):
        for code in (401, 403):
            with self.subTest(code=code):
                self.conn.execute("DELETE FROM items WHERE id LIKE 'sfin%'")
                self.conn.execute("DELETE FROM job_runs")
                self._bridge()
                told = self._sweep(code) or ""
                self.assertIn("Sample Bridge", told)
                # the row has no fix button; a new token is the way back
                self.assertIn("setup token", told)
                self.assertNotIn("→ fix", told)
                self.assertIsNone(self._sweep(code))      # told once
                for item in ("sfin-demo", "sfin-demo:bank"):
                    self.assertTrue(
                        link_alert._is_link_issue(self._status(item)), item)

    def test_a_deleted_coinbase_key(self):
        item = coinbase.link(self.conn, "main", KEY_NAME, _PEM)
        told = self._sweep(401) or ""
        self.assertIn("Coinbase", told)
        self.assertIn("new API key", told)
        self.assertNotIn("→ fix", told)
        self.assertIsNone(self._sweep(401))
        self.assertTrue(link_alert._is_link_issue(self._status(item)))

    def test_an_outage_is_not_a_refused_key(self):
        self._bridge()
        item = coinbase.link(self.conn, "main", KEY_NAME, _PEM)
        self.assertIsNone(self._sweep(500))
        for i in ("sfin-demo", item):
            self.assertTrue(self._status(i).startswith("error:"))
            self.assertFalse(link_alert._is_link_issue(self._status(i)))

    def test_a_linked_backup_takes_over_at_once(self):
        # an account's second source serves as soon as the first is refused,
        # not two days later when its balance reads as stale
        self._bridge()
        self._sweep(403)
        self.assertFalse(links._healthy({
            "status": self._status("sfin-demo:bank"), "aggregator":
            "simplefin", "updated_at": dt.datetime.now(dt.timezone.utc),
            "user_removed_at": None}))


if __name__ == "__main__":
    unittest.main()
