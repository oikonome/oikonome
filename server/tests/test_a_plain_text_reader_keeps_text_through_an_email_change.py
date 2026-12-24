"""A person who asked for plain-text mail is told about a change of their
sign-in email in plain text, at the address the account leaves.

Their choice follows them to the new address the moment the change
commits, and the notice to the address left behind is sent after that. The
face of that notice is therefore the one the address had BEFORE its
choices moved: read afterwards, the address has none, and a reader who
asked for text would get the designed mail for the one message that tells
them their account moved. The same holds when the change is undone: the
address the account is moved back from hears it in the format it had
chosen.
"""

import os
import re
import threading
import time
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine import budget
from oikonome.notify import email_prefs

from .util import _ensure_db

PW = "correct-horse-battery"
BASE = "https://oik.test"
SMTP = {"configured": True, "host": "relay.example.test", "port": 587,
        "user": None, "password": None, "sender": "app@example.test",
        "starttls": True, "no_verify": False}


class APlainTextReaderKeepsTextThroughAnEmailChange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.appmod = appmod

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.c = TestClient(self.appmod.app)
        self.old = f"pt-{uuid.uuid4().hex[:10]}@example.dev"
        self.new = f"pt-new-{uuid.uuid4().hex[:8]}@example.dev"
        r = self.c.post("/api/signup",
                        data={"email": self.old, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = self.c.get("/api/me").json()["tenant_id"]
        # an address that proved its mailbox is the one given a way back
        admin = tenancy.admin_connect()
        try:
            admin.execute("UPDATE users SET verified_at=now() WHERE email=%s",
                          (self.old,))
            admin.commit()
        finally:
            admin.close()

    def _plain_addresses(self):
        tc = tenancy.tenant_connect(self.tid)
        try:
            row = tc.execute("SELECT config FROM tenant_settings").fetchone()
        finally:
            tc.close()
        return email_prefs.plain_set((row or {}).get("config") or {})

    def _mailed(self, act, to):
        """Run `act` with the relay captured; the one message sent to
        `to`, as (text, html). Counted only once every sender the act
        started has finished, so a second copy sent late is seen too."""
        sent = []
        started = []
        real = threading.Thread

        class _Recorded(real):
            # the app's own senders, not the test client's machinery
            def start(self):
                if getattr(getattr(self, "_target", None), "__module__",
                           "") == self_mod:
                    started.append(self)
                super().start()

        self_mod = self.appmod.__name__
        with mock.patch.object(self.appmod, "_smtp_for", return_value=SMTP), \
                mock.patch("oikonome.web.report.send",
                           lambda subj, plain, html, rcpt, **kw:
                           sent.append((rcpt, plain, html))), \
                mock.patch.object(self.appmod, "_security_fan_out"), \
                mock.patch.object(self.appmod, "_deliver_reset"), \
                mock.patch("threading.Thread", _Recorded), \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE}):
            act()
            deadline = time.time() + 5
            for t in list(started):
                t.join(max(0.0, deadline - time.time()))
            self.assertFalse([t for t in started if t.is_alive()],
                             "a sender was still running")
        mine = [(p, h) for r, p, h in sent if r == [to]]
        self.assertEqual(len(mine), 1, sent)
        return mine[0]

    def _change(self):
        r = self.c.post("/api/email/change",
                        data={"new_email": self.new, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)

    def test_the_notice_to_the_address_left_has_no_html_part(self):
        r = self.c.post("/api/me/email", json={"kind": "plain", "on": True})
        self.assertEqual(r.status_code, 200, r.text)
        text, html = self._mailed(self._change, self.old)
        self.assertIsNone(html)
        self.assertIn("/account/email-revert?token=", text)
        # and the choice itself went with the person
        self.assertEqual(self._plain_addresses(), {self.new})

    def test_the_notice_that_it_was_undone_has_no_html_part(self):
        self.c.post("/api/me/email", json={"kind": "plain", "on": True})
        text, _html = self._mailed(self._change, self.old)
        token = re.search(r"email-revert\?token=(\S+)", text).group(1)

        def revert():
            r = TestClient(self.appmod.app).post(
                "/account/email-revert", data={"token": token})
            self.assertEqual(r.status_code, 200, r.text)

        _text, html = self._mailed(revert, self.new)
        self.assertIsNone(html)
        self.assertEqual(self._plain_addresses(), {self.old})

    def test_plain_chosen_only_at_the_new_address_dresses_the_undo(self):
        """The person asked for text after the move, so the original
        address never had the choice. The notice that the move was undone
        goes to the address that did."""
        text, html = self._mailed(self._change, self.old)
        self.assertIsNotNone(html)
        token = re.search(r"email-revert\?token=(\S+)", text).group(1)
        r = self.c.post("/api/me/email", json={"kind": "plain", "on": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._plain_addresses(), {self.new})

        def revert():
            r = TestClient(self.appmod.app).post(
                "/account/email-revert", data={"token": token})
            self.assertEqual(r.status_code, 200, r.text)

        _text, html = self._mailed(revert, self.new)
        self.assertIsNone(html)

    def test_a_notice_sent_with_no_face_handed_over_uses_the_households(
            self):
        """Called on their own, the two senders still send: the notice to
        the address left asks the household for that address's face, the
        undo notice takes the household's theme."""
        tc = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(tc) as cfg:
                cfg["theme"] = "light"
        finally:
            tc.close()
        gone = f"pt-gone-{uuid.uuid4().hex[:8]}@example.dev"
        _text, html = self._mailed(
            lambda: self.appmod._deliver_email_change_notice(
                self.old, self.new, self.tid, None), self.old)
        self.assertIn("<!--mail-end:light-->", html)
        _text, html = self._mailed(
            lambda: self.appmod._deliver_email_reverted_notice(
                gone, self.tid), gone)
        self.assertIn("<!--mail-end:light-->", html)
        self.c.post("/api/me/email", json={"kind": "plain", "on": True})
        _text, html = self._mailed(
            lambda: self.appmod._deliver_email_change_notice(
                self.old, self.new, self.tid, None), self.old)
        self.assertIsNone(html)

    def test_a_reader_of_the_designed_mail_still_gets_it(self):
        _text, html = self._mailed(self._change, self.old)
        self.assertIsNotNone(html)


if __name__ == "__main__":
    unittest.main()
