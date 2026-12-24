"""An address that asked for plain-text mail gets a message with no HTML
part at all.

A text-only message is ONE text/plain body: not a multipart/alternative
with an empty or stripped HTML half, and no inline image parts, because a
client that prefers HTML shows whatever HTML part exists. Real attachments
still travel, around the text body.

Household mail is one message per recipient, so the choice is made per
copy: on one send, the address that chose plain text gets text and the
address beside it gets the designed mail. The unsubscribe footer and a
per-recipient section keep working on a text-only copy.
"""
import os
import unittest
from unittest import mock

from oikonome.notify import mailact, mailkit, unsubscribe
from oikonome.web import report

SMTP = {"configured": True, "host": "relay.example.test", "port": 587,
        "user": None, "password": None, "sender": "app@example.test",
        "starttls": True, "no_verify": False}
TID = "00000000-0000-4000-8000-000000000001"


def _wire(**kw):
    """The message `report.send` would hand to the relay."""
    with mock.patch.object(report, "_smtp_deliver") as deliver, \
            mock.patch.object(report, "_record_outcome"):
        report.send(smtp=SMTP, bcc=False, **kw)
    return deliver.call_args.args[0]


def _designed():
    with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": ""}):
        return mailkit.render(mailkit.Message(
            heading="Savings goal update", paragraphs=["Halfway there."],
            household=True), "dark")


class ATextOnlyMessage(unittest.TestCase):
    def test_no_html_is_a_single_text_plain_body(self):
        msg = _wire(subject="s", plain="hello\n", html=None,
                    recipients=["pat@example.test"])
        self.assertFalse(msg.is_multipart())
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertEqual(msg.get_content(), "hello\n")

    def test_with_an_attachment_it_is_mixed_around_a_text_body(self):
        msg = _wire(subject="s", plain="hello\n", html=None,
                    recipients=["pat@example.test"],
                    attachments=[("packet.pdf", b"%PDF-1.4", "application/pdf")])
        self.assertEqual(msg.get_content_type(), "multipart/mixed")
        kinds = [p.get_content_type() for p in msg.iter_parts()]
        self.assertEqual(kinds, ["text/plain", "application/pdf"])
        self.assertNotIn("text/html", [p.get_content_type()
                                       for p in msg.walk()])

    def test_a_text_only_copy_still_carries_the_unsubscribe_headers(self):
        """The mail client's own unsubscribe button is built from the
        headers, which a copy with no HTML part must not lose."""
        with mock.patch.dict(os.environ,
                             {"OIKONOME_BASE_URL": "https://oik.test"}):
            plain, html, url = unsubscribe.decorate(
                "Needs you: one charge to file.\n", None, TID,
                "pat@example.test")
        msg = _wire(subject="s", plain=plain, html=html,
                    recipients=["pat@example.test"], list_unsubscribe=url)
        self.assertFalse(msg.is_multipart())
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertIn(url, msg.get_content())
        self.assertEqual(msg["List-Unsubscribe"], f"<{url}>")
        self.assertEqual(msg["List-Unsubscribe-Post"],
                         "List-Unsubscribe=One-Click")

    def test_a_designed_message_still_has_both_parts_and_its_image(self):
        plain, html = _designed()
        msg = _wire(subject="s", plain=plain, html=html,
                    recipients=["pat@example.test"])
        kinds = [p.get_content_type() for p in msg.walk()]
        self.assertIn("multipart/alternative", kinds)
        self.assertIn("text/html", kinds)
        self.assertIn("image/png", kinds)


class TheFaceIsChosenPerCopy(unittest.TestCase):
    CFG = {"theme": "light", "email_prefs": {"plain": ["pat@example.test"]}}

    def _each(self, html, **kw):
        sent = {}

        def _send(subject, p, h, to, **k):
            sent[to[0]] = (p, h, k)

        with mock.patch.object(report, "send", side_effect=_send), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()), \
                mock.patch.dict(os.environ,
                                {"OIKONOME_BASE_URL": "https://oik.test"}):
            out = report.send_each(
                "s", "text body\n", html,
                ["Pat@Example.test", "sam@example.test"], smtp=SMTP, **kw)
        self.assertTrue(all(r["ok"] for r in out), out)
        return sent

    def test_the_address_that_chose_plain_gets_text_and_the_other_html(self):
        _plain, html = _designed()
        sent = self._each(html, cfg=self.CFG)
        self.assertIsNone(sent["Pat@Example.test"][1])
        self.assertEqual(sent["sam@example.test"][1], html)

    def test_without_the_households_settings_every_copy_is_designed(self):
        _plain, html = _designed()
        sent = self._each(html)
        self.assertEqual({h for _p, h, _k in sent.values()}, {html})

    def test_no_html_at_all_sends_every_copy_as_text(self):
        sent = self._each(None, cfg={"theme": "light"})
        self.assertEqual({h for _p, h, _k in sent.values()}, {None})

    def test_a_text_copy_keeps_its_section_and_its_unsubscribe(self):
        _plain, html = _designed()
        sent = self._each(
            html, cfg=self.CFG, unsubscribe=TID,
            personal=lambda r: ("NEEDS YOU", "<p>NEEDS YOU</p>"))
        p, h, k = sent["Pat@Example.test"]
        self.assertIsNone(h)
        self.assertLess(p.index("NEEDS YOU"), p.index("Sent to pat@"))
        self.assertIn("/unsubscribe?token=", p)
        self.assertTrue(k["list_unsubscribe"])
        p2, h2, _k2 = sent["sam@example.test"]
        self.assertLess(h2.index("NEEDS YOU"), h2.index("Unsubscribe</a>"))
        self.assertTrue(h2.endswith("</div></div>"))


class TheFooterAndTheSectionAcceptNoHtml(unittest.TestCase):
    def test_decorate_returns_none_for_none(self):
        with mock.patch.dict(os.environ,
                             {"OIKONOME_BASE_URL": "https://oik.test"}):
            plain, html, url = unsubscribe.decorate(
                "body\n", None, TID, "pat@example.test")
        self.assertIsNone(html)
        self.assertIn(url, plain)

    def test_attach_returns_none_for_none(self):
        plain, html = mailact.attach("body\n", None, "EXTRA", "<p>EXTRA</p>")
        self.assertIsNone(html)
        self.assertIn("EXTRA", plain)
        self.assertEqual(mailact.attach("body\n", None, "", ""),
                         ("body\n", None))

    def test_household_mail_carries_exactly_one_footer(self):
        plain, html = _designed()
        with mock.patch.dict(os.environ,
                             {"OIKONOME_BASE_URL": "https://oik.test"}):
            plain, html, _url = unsubscribe.decorate(
                plain, html, TID, "pat@example.test")
        self.assertEqual(html.count("font-size:12px"), 1)
        self.assertNotIn("Sent by Oikonome.", html)
        self.assertNotIn("Sent by Oikonome.", plain)
        self.assertEqual(plain.count("\n--\n"), 1)


if __name__ == "__main__":
    unittest.main()
