"""The quiet-collector alert links the Doctor page only on copies for
people who can open it.

The Doctor page is behind the sign-in. A household can also mail people
who hold no account (extra recipients): a button that lands them on a
sign-in page they have no password for is worse than no button. So one
alert is rendered twice — with the button for account holders, with the
page named in words for everyone else — and with no base URL that is safe
in recurring mail nobody gets a link at all.
"""

import os
import unittest
import uuid
from unittest import mock

from oikonome.db import tenancy
from oikonome.jobs import worker
from oikonome.sync import heartbeat

from . import mailfaces
from .util import accept_recipient_invite, make_db, write_config

RELAY = {"configured": True, "host": "relay.example.test", "port": 587}


class QuietCollectorAlertLinkTests(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        tag = uuid.uuid4().hex[:8]
        self.holder = f"holder-{tag}@example.test"
        self.guest = f"guest-{tag}@example.test"
        admin = tenancy.admin_connect()
        try:
            admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash) "
                "VALUES (%s, %s, 'x')", (self.tid, self.holder))
            admin.commit()
        finally:
            admin.close()
        write_config(self.conn, email_recipients=[self.holder, self.guest])
        accept_recipient_invite(self.tid, self.holder, self.guest)
        heartbeat.stamp(self.conn, "s1", label="S One")
        self.conn.execute(
            "UPDATE script_heartbeats SET expected_hours=24, alerts=1, "
            "last_push = now() - make_interval(hours => 60) "
            "WHERE source='s1'")

    def _alert(self, base):
        sent = {}

        def send(subject, plain, html, to, **kw):
            sent[to[0]] = (plain, html)

        with mock.patch("oikonome.web.report.resolve_smtp",
                        return_value=RELAY), \
                mock.patch("oikonome.web.report.send", side_effect=send), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()), \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": base}):
            out = worker.script_alert_tenant(self.tid)
        self.assertEqual(out, {"alerted": 1})
        self.assertEqual(set(sent), {self.holder, self.guest})
        return sent

    def test_only_the_account_holders_copy_carries_the_button(self):
        sent = self._alert(mailfaces.BASE)
        doctor = f"{mailfaces.BASE}/app/doctor"
        plain, html = sent[self.holder]
        self.assertIn(doctor, plain)
        self.assertIn(doctor, mailfaces.hrefs(html))
        plain, html = sent[self.guest]
        self.assertNotIn("/app/doctor", plain)
        self.assertNotIn("/app/doctor", html)
        self.assertIn("Doctor page", plain)
        # both were told the same thing about the collector
        for p, _ in sent.values():
            self.assertIn("S One", p)

    def test_without_a_mailable_base_nobody_gets_a_link(self):
        sent = self._alert("http://192.0.2.10:8042")
        for plain, html in sent.values():
            self.assertNotIn("/app/doctor", plain)
            self.assertNotIn("/app/doctor", html)
            self.assertNotIn("192.0.2.10", html)
            self.assertIn("Doctor page", plain)


if __name__ == "__main__":
    unittest.main()
