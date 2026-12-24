"""A mail whose purpose is one link shows that link as a button on a line
of its own, under a heading and a sentence — and shows nothing else about
it.

Three ways such a mail can fail its reader:

* a reset mail that was one line with the link inside the sentence: a
  mail client's own header panel can sit on top of a one-line body, and
  the link is never seen;
* a notice that says "reset your password" and carries no way to: a mail
  that tells the person to do something in the product carries the link
  to where that is done (the request page, never a token, and only under
  the pinned origin);
* a sentence under the button about the button not working, with the
  address written out: the designed body carries the button alone, and
  the address travels in the text part of the same message.
"""
import os
import re
import unittest
from unittest import mock

from . import mailfaces
from .util import _ensure_db

SMTP = dict(mailfaces.SMTP, starttls=True, no_verify=False)
TO = "pat@example.test"


class _Wire(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()
        from oikonome.web import app as appmod
        cls.appmod = appmod

    def wire(self, deliver, *args, base=mailfaces.BASE, face="dark"):
        """The message handed to the relay: both parts, as a mail client
        receives them."""
        from oikonome.web import report
        with mock.patch.object(self.appmod, "_smtp_for", return_value=SMTP), \
                mock.patch.object(self.appmod, "_login_face",
                                  return_value=face), \
                mock.patch.object(self.appmod, "_security_fan_out"), \
                mock.patch.object(report, "_smtp_deliver") as relay, \
                mock.patch.object(report, "_record_outcome"), \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": base,
                                             "OIKONOME_SUPPORT_EMAIL": ""}):
            deliver(*args)
        self.assertEqual(relay.call_count, 1)
        msg = relay.call_args.args[0]
        plain = msg.get_body(("plain",)).get_content()
        html = msg.get_body(("html",))
        return plain, (mailfaces.strip_images(html.get_content())
                       if html is not None else None)


class AResetLinkNobodyCanMiss(_Wire):
    def test_a_reset_link_nobody_could_find(self):
        plain, html = self.wire(self.appmod._deliver_reset, TO, "tok123")
        url = f"{mailfaces.BASE}/reset?token=tok123"
        # a heading, then a sentence, then the button alone on its line
        h = html.index("<h2")
        s = html.index("Someone asked to reset the password")
        button = re.search(
            r'<p[^>]*><a href="([^"]+)"[^>]*>Reset your password</a></p>',
            html)
        self.assertIsNotNone(button)
        self.assertEqual(button.group(1), url)
        self.assertLess(h, s)
        self.assertLess(s, button.start())
        self.assertIn(">Reset your password</h2>", html)
        self.assertIn("display:inline-block", button.group(0))
        # the link is not inside a sentence
        self.assertNotRegex(html, r"[a-z,] <a href=\"" + re.escape(url))
        # and the text part has it on a line of its own
        self.assertIn(f"\n\n{url}\n\n", plain)

    def test_it_still_says_what_to_do_if_it_was_not_you(self):
        plain, html = self.wire(self.appmod._deliver_reset, TO, "tok123")
        for body in (plain, html):
            self.assertIn("your password stays as it is", body)
            self.assertIn("1 hour", body)


class ToldToResetAndGivenTheWay(_Wire):
    def test_told_to_reset_given_no_way_to(self):
        plain, html = self.wire(
            self.appmod._deliver_factor_cleared_notice, TO)
        url = f"{mailfaces.BASE}/forgot"
        self.assertEqual(mailfaces.hrefs(html).count(url), 1)
        self.assertIn(">Reset your password</a>", html)
        self.assertIn(f"\n\n{url}\n", plain)
        # the page that mails a reset link, never a token
        self.assertNotIn("token=", html + plain)

    def test_without_a_pinned_origin_it_says_the_way_in_words(self):
        plain, html = self.wire(
            self.appmod._deliver_factor_cleared_notice, TO, base="")
        self.assertNotIn("href", html)
        self.assertNotIn("http", plain)
        for body in (plain, html):
            self.assertIn("Forgot password on the sign-in page", body)

    def test_the_security_change_notice_keeps_its_rule_of_no_link(self):
        """Its remedy is a reset the person starts from the sign-in page
        they already know, never from a mail: a link here is the one a
        forged copy of this notice would carry."""
        for change in ("password", "totp_disabled", "passkey_added"):
            plain, html = self.wire(self.appmod._deliver_security_notice,
                                    TO, mailfaces.TID, change)
            self.assertEqual(mailfaces.hrefs(html),
                             [f"{mailfaces.BASE}/app/"], change)
            self.assertNotIn("http", plain)
            for body in (plain, html):
                self.assertIn("choose Forgot password on the sign-in page",
                              body)


class TheButtonStandsAlone(_Wire):
    def test_no_button_not_working_part(self):
        for deliver, args, url in (
                (self.appmod._deliver_reset, (TO, "tok123"),
                 f"{mailfaces.BASE}/reset?token=tok123"),
                (self.appmod._deliver_factor_cleared_notice, (TO,),
                 f"{mailfaces.BASE}/forgot")):
            plain, html = self.wire(deliver, *args)
            with self.subTest(url=url):
                # in the designed body the address is the button's target
                # and nothing else: not written out, not explained
                self.assertEqual(html.count(url), 1)
                self.assertIn(f'href="{url}"', html)
                low = html.lower()
                for said in ("if the button", "not working", "does not open",
                             "copy this address", "into your browser"):
                    self.assertNotIn(said, low)
                # it travels in the text part of the same message
                self.assertIn(f"\n{url}\n", plain)


class TheLogLineIsStillTheFallback(_Wire):
    """Building the mail is inside the same guard as sending it: a face
    that cannot be resolved, or a body that cannot be built, must still
    end at the logged link and never at an exception — the response to a
    reset request is the same whatever happened."""

    def test_a_failure_while_building_reaches_the_logged_link(self):
        a = self.appmod
        with mock.patch.object(a, "_smtp_for", return_value=SMTP), \
                mock.patch.object(a, "_login_face",
                                  side_effect=RuntimeError("boom")), \
                mock.patch("oikonome.web.report.send") as send, \
                mock.patch.object(a, "_log_link") as logged, \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": mailfaces.BASE}):
            a._deliver_reset(TO, "tok123")
            a._deliver_unlock(TO, "tok456")
        send.assert_not_called()
        self.assertEqual([c.args[2] for c in logged.call_args_list],
                         ["/reset?token=tok123", "/unlock?token=tok456"])

    def test_a_token_link_is_never_mailed_without_a_pinned_origin(self):
        a = self.appmod
        with mock.patch.object(a, "_smtp_for", return_value=SMTP), \
                mock.patch("oikonome.web.report.send") as send, \
                mock.patch.object(a, "_log_link") as logged, \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": ""}):
            a._deliver_reset(TO, "tok123")
        send.assert_not_called()
        logged.assert_called_once()


if __name__ == "__main__":
    unittest.main()
