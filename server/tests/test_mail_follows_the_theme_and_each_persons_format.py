"""Mail follows the household's theme, and each person's own choice of
format — with no second setting for the same preference.

* A household whose theme is Light gets light mail. Dark, Auto and a
  household that never chose get dark: only an explicit Light changes what
  anyone's mail looks like.
* A person who chose plain text gets every mail as text only, with no
  HTML part; the person beside them on the same household's mail is not
  affected.

Read end to end from a household's settings as the database stores them, because the
failure this guards is a sender that never asks: it would keep sending
its own colours to everyone.
"""
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.notify import mailkit

from . import mailfaces
from .util import _ensure_db

PW = "correct-horse-battery"
MEMBER_PW = "family-member-pass"
SMTP = dict(mailfaces.SMTP, starttls=True, no_verify=False)
DARK, LIGHT = mailkit.PALETTES["dark"].bg, mailkit.PALETTES["light"].bg


class _Household(unittest.TestCase):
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
        self.owner = TestClient(self.appmod.app)
        self.email = f"own-{uuid.uuid4().hex[:8]}@example.test"
        self.owner.post("/api/signup", data={"email": self.email,
                                             "password": PW})
        self.owner.post("/api/auth/elevate", json={"password": PW})
        self.tid = self.owner.get("/api/me").json()["tenant_id"]

    def member(self):
        r = self.owner.post("/api/invites", json={
            "label": "partner", "role": "member", "password": PW})
        token = r.json()["url"].rsplit("token=", 1)[1]
        c = TestClient(self.appmod.app)
        email = f"member-{uuid.uuid4().hex[:8]}@example.test"
        got = c.post("/api/invite/claim", json={
            "token": token, "email": email, "password": MEMBER_PW})
        self.assertEqual(got.status_code, 200, got.text)
        return c, email

    def theme(self, value):
        r = self.owner.post("/api/settings", json={"theme": value})
        self.assertEqual(r.status_code, 200, r.text)

    def wire(self, deliver, *args):
        """What the relay is handed, with the face read for real."""
        from oikonome.web import report
        with mock.patch.object(self.appmod, "_smtp_for", return_value=SMTP), \
                mock.patch.object(self.appmod, "_security_fan_out"), \
                mock.patch.object(report, "_smtp_deliver") as relay, \
                mock.patch.object(report, "_record_outcome"), \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": mailfaces.BASE}):
            deliver(*args)
        self.assertEqual(relay.call_count, 1)
        return relay.call_args.args[0]

    def html_of(self, msg):
        part = msg.get_body(("html",))
        return (mailfaces.strip_images(part.get_content())
                if part is not None else None)


class MailMatchesTheThemeSelection(_Household):
    def test_a_light_household_gets_light_mail(self):
        self.theme("light")
        for deliver, args in (
                (self.appmod._deliver_reset, (self.email, "tok1")),
                (self.appmod._deliver_security_notice,
                 (self.email, self.tid, "password")),
                (self.appmod._deliver_factor_cleared_notice, (self.email,))):
            html = self.html_of(self.wire(deliver, *args))
            self.assertIn(f"background:{LIGHT}", html)
            self.assertNotIn(DARK, html)

    def test_dark_auto_and_never_chosen_get_dark_mail(self):
        for value in (None, "dark", "auto", ""):
            if value is not None:
                self.theme(value)
            with self.subTest(theme=value):
                html = self.html_of(self.wire(self.appmod._deliver_reset,
                                              self.email, "tok1"))
                self.assertIn(f"background:{DARK}", html)
                self.assertNotIn(LIGHT, html)

    def test_an_address_with_no_account_gets_dark_mail(self):
        html = self.html_of(self.wire(self.appmod._deliver_reset,
                                      "nobody@example.test", "tok1"))
        self.assertIn(f"background:{DARK}", html)

    def test_an_invitation_wears_the_inviting_households_theme(self):
        self.theme("light")
        html = self.html_of(self.wire(
            self.appmod._deliver_recipient_invite, "guest@example.test",
            "tok2", self.tid, self.email, SMTP, True))
        self.assertIn(f"background:{LIGHT}", html)
        self.assertIn(f"<b>{self.email}</b> invited you", html)

    def test_the_household_invitation_names_who_is_asking(self):
        self.theme("light")
        from oikonome.web import report
        sent = {}
        with mock.patch.object(report, "resolve_smtp", return_value=SMTP), \
                mock.patch.object(
                    report, "send",
                    side_effect=lambda s, p, h, to, **k: sent.update(
                        plain=p, html=h, to=to)), \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": mailfaces.BASE}):
            r = self.owner.post("/api/invites", json={
                "label": "kin@example.test", "role": "member",
                "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(sent.get("to"), ["kin@example.test"], r.text)
        self.assertIn(f"{self.email} invited you to join their household",
                      sent["plain"])
        self.assertIn(f"background:{LIGHT}", sent["html"])
        self.assertIn("If you don't know who this is", sent["plain"])
        url = [u for u in mailfaces.hrefs(sent["html"]) if "token=" in u]
        self.assertEqual(len(url), 1)
        self.assertTrue(url[0].startswith(mailfaces.BASE + "/app/invite?"))


class ThePersonWhoChosePlainTextGetsTextOnly(_Household):
    def test_the_settings_option_for_non_html_emails(self):
        self.theme("light")
        member, member_email = self.member()
        r = member.post("/api/me/email", json={"kind": "plain", "on": True})
        self.assertEqual(r.status_code, 200, r.text)
        # their own transactional mail: one text/plain body
        for deliver, args in (
                (self.appmod._deliver_reset, (member_email, "tok1")),
                (self.appmod._deliver_security_notice,
                 (member_email, self.tid, "password"))):
            msg = self.wire(deliver, *args)
            self.assertFalse(msg.is_multipart())
            self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertIn(f"\n\n{mailfaces.BASE}/reset?token=tok1\n",
                      self.wire(self.appmod._deliver_reset, member_email,
                                "tok1").get_content())
        # the owner beside them still gets the designed mail
        msg = self.wire(self.appmod._deliver_reset, self.email, "tok1")
        self.assertIn(f"background:{LIGHT}", self.html_of(msg))

    def test_household_mail_is_text_for_them_and_designed_for_the_rest(self):
        from oikonome.db import tenancy
        from oikonome.engine import budget
        from oikonome.jobs import link_alert
        from oikonome.web import report
        member, member_email = self.member()
        member.post("/api/me/email", json={"kind": "plain", "on": True})
        conn = tenancy.tenant_connect(self.tid)
        try:
            cfg = budget.load_config(conn)
        finally:
            conn.close()
        sent = {}
        with mock.patch.object(
                report, "send",
                side_effect=lambda s, p, h, to, **k: sent.update(
                    {to[0]: (p, h)})), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()), \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": mailfaces.BASE}):
            link_alert.notify(
                [{"name": "Example Bank", "old": "ok",
                  "new": "error:ITEM_LOGIN_REQUIRED"}],
                [self.email, member_email], smtp=SMTP,
                unsubscribe=self.tid, cfg=cfg)
        self.assertIsNone(sent[member_email][1])
        self.assertIn(f"\n\n{mailfaces.BASE}/app/accounts\n",
                      sent[member_email][0])
        self.assertIn("/unsubscribe?token=", sent[member_email][0])
        self.assertIn(f"background:{DARK}", sent[self.email][1])

    def test_a_scheduled_report_is_its_text_mirror_alone_for_them(self):
        from oikonome.jobs import worker
        from oikonome.web import report
        member, member_email = self.member()
        member.post("/api/me/email", json={"kind": "plain", "on": True})
        both = [self.email, member_email]
        sent = {}
        with mock.patch.object(report, "resolve_smtp", return_value=SMTP), \
                mock.patch.object(worker, "_recipients_detail",
                                  return_value=(both, both, False)), \
                mock.patch.object(worker, "_live_mail_route",
                                  return_value=(both, SMTP)), \
                mock.patch.object(
                    report, "send",
                    side_effect=lambda s, p, h, to, **k: sent.update(
                        {to[0]: (p, h)})), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()), \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": mailfaces.BASE}):
            worker.email_tenant(self.tid, send_it=True, force_email=True)
        self.assertEqual(set(sent), set(both))
        plain, html = sent[member_email]
        self.assertIsNone(html)
        self.assertIn("/unsubscribe?token=", plain)
        # the same report, designed, for the person beside them
        self.assertIn(f"background:{DARK}", sent[self.email][1])
        self.assertEqual(plain.split("\n\n--\n")[0],
                         sent[self.email][0].split("\n\n--\n")[0])

    def test_the_test_button_sends_each_copy_in_its_own_format(self):
        from oikonome.web import report
        self.theme("light")
        self.owner.post("/api/settings", json={"email_prefs_set": {
            "address": self.email, "kind": "plain", "on": True}})
        sent = {}
        from oikonome.jobs import worker
        with mock.patch.object(report, "resolve_smtp", return_value=SMTP), \
                mock.patch.object(worker, "_recipients_and_raw",
                                  return_value=([self.email,
                                                 "guest@example.test"],
                                                [self.email,
                                                 "guest@example.test"])), \
                mock.patch.object(
                    report, "send",
                    side_effect=lambda s, p, h, to, **k: sent.update(
                        {to[0]: (p, h)})), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()):
            r = self.owner.post("/api/settings/smtp-test")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(sent[self.email][1])
        self.assertIn(f"background:{LIGHT}", sent["guest@example.test"][1])


if __name__ == "__main__":
    unittest.main()
