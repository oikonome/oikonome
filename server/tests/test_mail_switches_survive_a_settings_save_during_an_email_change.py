"""A person's mail switches follow them to a new sign-in address even when
the owner saves the mail settings at the same moment.

A settings save forgets the switches of every address that is neither on
the household's mail list nor signs in here. If the address change were
written first and the switches moved after, a save landing between the two
would see the old address nowhere — not on the users table, not on the
list — and forget its switches, and the move would then find nothing. The
address and the switches move in one transaction, so there is no such
moment: a save run the instant the address change has committed already
finds the switches under the new address. Same for an undo.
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
SMTP = {"configured": True, "host": "relay.invalid", "port": 587,
        "user": None, "password": None, "sender": "noreply@relay.invalid",
        "starttls": True, "no_verify": False}


class MailSwitchesSurviveASettingsSaveDuringAnEmailChange(unittest.TestCase):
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
        self.old = f"sw-{uuid.uuid4().hex[:10]}@example.dev"
        self.new = f"sw-new-{uuid.uuid4().hex[:8]}@example.dev"
        r = self.c.post("/api/signup",
                        data={"email": self.old, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.tid = self.c.get("/api/me").json()["tenant_id"]
        admin = tenancy.admin_connect()
        try:
            admin.execute("UPDATE users SET verified_at=now() WHERE email=%s",
                          (self.old,))
            admin.commit()
        finally:
            admin.close()
        # one kind off and text-only mail, for this sign-in address only
        for body in ({"kind": "monthly", "on": False},
                     {"kind": "plain", "on": True}):
            r = self.c.post("/api/me/email", json=body)
            self.assertEqual(r.status_code, 200, r.text)

    def _cfg(self):
        tc = tenancy.tenant_connect(self.tid)
        try:
            row = tc.execute("SELECT config FROM tenant_settings").fetchone()
        finally:
            tc.close()
        return (row or {}).get("config") or {}

    def _owner_saves_mail_settings(self):
        """What the settings door does to the switches on every mail-list
        save: under the config lock, forget each address that is neither
        on the list nor signs in here."""
        from oikonome.web import api_settings
        tc = tenancy.tenant_connect(self.tid)
        try:
            with budget.config_txn(tc) as cfg:
                email_prefs.keep_only(
                    cfg, api_settings._mail_addresses(tc, cfg))
        finally:
            tc.close()

    def _saving_after_every_admin_commit(self, act):
        """Run `act` with the owner's settings save run each time an admin
        connection is closed — after the door's transaction has committed
        the new address, and before anything the door does after it."""
        real_connect = tenancy.admin_connect
        saves = []
        test = self

        class _Admin:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.close()

            def close(self):
                self._conn.close()
                test._owner_saves_mail_settings()
                saves.append(True)

        started = []
        real_thread = threading.Thread
        mod = self.appmod.__name__

        class _Recorded(real_thread):
            def start(self):
                if getattr(getattr(self, "_target", None), "__module__",
                           "") == mod:
                    started.append(self)
                super().start()

        sent = []
        with mock.patch.object(tenancy, "admin_connect",
                               lambda *a, **kw: _Admin(
                                   real_connect(*a, **kw))), \
                mock.patch.object(self.appmod, "_smtp_for",
                                  return_value=SMTP), \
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
        self.assertTrue(saves, "the save never ran")
        return sent

    def _assert_switches_under(self, address):
        cfg = self._cfg()
        self.assertEqual(email_prefs.off_sets(cfg)["monthly"], {address})
        self.assertEqual(email_prefs.plain_set(cfg), {address})

    def _change(self):
        r = self.c.post("/api/email/change",
                        data={"new_email": self.new, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_save_as_the_change_commits_leaves_the_switches_moved(self):
        sent = self._saving_after_every_admin_commit(self._change)
        self._assert_switches_under(self.new)
        # and the notice to the address left is in the format it had
        # chosen, read before its switches moved away
        mine = [(p, h) for r, p, h in sent if r == [self.old]]
        self.assertEqual(len(mine), 1, sent)
        self.assertIsNone(mine[0][1])

    def test_a_save_as_an_undo_commits_leaves_the_switches_moved_back(self):
        sent = self._saving_after_every_admin_commit(self._change)
        text = [p for r, p, _h in sent if r == [self.old]][0]
        token = re.search(r"email-revert\?token=(\S+)", text).group(1)
        self._assert_switches_under(self.new)

        def revert():
            r = TestClient(self.appmod.app).post(
                "/account/email-revert", data={"token": token})
            self.assertEqual(r.status_code, 200, r.text)

        sent = self._saving_after_every_admin_commit(revert)
        self._assert_switches_under(self.old)
        # the address the undo leaves hears it in its own format
        mine = [(p, h) for r, p, h in sent if r == [self.new]]
        self.assertEqual(len(mine), 1, sent)
        self.assertIsNone(mine[0][1])


if __name__ == "__main__":
    unittest.main()
