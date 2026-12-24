"""Every mail a person receives is built by the one mail kit, in the face
chosen for that copy.

Walked for each mail and each face:

* the dark and the light body carry their own palette's background and
  none of the other's — a sender that kept its own colours would show a
  dark-theme household a white mail, or the reverse;
* a mail whose purpose is a link has exactly ONE link to it, the button,
  and the address is never written out in the designed body — it travels
  in the text part, on a line of its own, where a client that shows no
  button makes it pressable;
* the plain face has no designed body at all;
* a mail that asks for nothing links nowhere but the brand header.
"""
import unittest

from oikonome.notify import mailkit

from . import mailfaces
from .util import _ensure_db

DARK_BG = mailkit.PALETTES["dark"].bg
LIGHT_BG = mailkit.PALETTES["light"].bg


class EveryCustomerMailWearsItsFace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()
        cls.mails = mailfaces.builders()

    def test_a_designed_face_carries_its_palette_and_none_of_the_other(self):
        for name, (build, _url, _ny) in self.mails.items():
            for face, mine, other in (("dark", DARK_BG, LIGHT_BG),
                                      ("light", LIGHT_BG, DARK_BG)):
                with self.subTest(mail=name, face=face):
                    _plain, html = build(face)
                    body = mailfaces.strip_images(html)
                    self.assertIn(f"background:{mine}", body)
                    self.assertNotIn(other, body)
                    dark, light = (mailkit.PALETTES["dark"],
                                   mailkit.PALETTES["light"])
                    theirs = light if face == "dark" else dark
                    # (the card colour is left out: light's is the white
                    # every button label wears)
                    for hexv in (theirs.ink, theirs.mut, theirs.line,
                                 theirs.blue):
                        self.assertNotIn(hexv, body)

    def test_an_action_mail_has_one_button_and_the_address_only_in_text(self):
        for name, (build, url, _ny) in self.mails.items():
            if url is None:
                continue
            for face in ("dark", "light"):
                with self.subTest(mail=name, face=face):
                    plain, html = build(face)
                    links = mailfaces.hrefs(html)
                    self.assertEqual(links.count(url), 1, links)
                    # nothing else to press but the brand header
                    self.assertEqual(
                        [u for u in links if u != url],
                        [f"{mailfaces.BASE}/app/"])
                    # the address is the button's target, never its text
                    import html as _h
                    body = mailfaces.strip_images(html)
                    self.assertEqual(body.count(_h.escape(url)), 1)
                    self.assertNotIn("copy this address", body.lower())
                    self.assertNotIn("button does not", body.lower())
                    self.assertIn(f"\n\n{url}\n", plain)

    def test_a_mail_that_asks_for_nothing_links_nowhere(self):
        for name, (build, url, _ny) in self.mails.items():
            if url is not None:
                continue
            with self.subTest(mail=name):
                plain, html = build("dark")
                self.assertEqual(mailfaces.hrefs(html),
                                 [f"{mailfaces.BASE}/app/"])
                self.assertNotIn("http", plain)

    def test_the_plain_face_has_no_designed_body(self):
        for name, (build, url, _ny) in self.mails.items():
            with self.subTest(mail=name):
                plain, html = build("plain")
                self.assertIsNone(html)
                self.assertTrue(plain.strip())
                self.assertNotIn("<", plain.replace("<asked>", ""))
                if url:
                    self.assertIn(f"\n\n{url}\n", plain)

    def test_the_text_part_is_the_same_in_every_face(self):
        for name, (build, _url, _ny) in self.mails.items():
            with self.subTest(mail=name):
                self.assertEqual(build("dark")[0], build("plain")[0])
                self.assertEqual(build("light")[0], build("plain")[0])

    def test_a_mail_someone_may_not_have_asked_for_says_what_to_do(self):
        for name, (build, _url, not_you) in self.mails.items():
            if not not_you:
                continue
            with self.subTest(mail=name):
                plain, html = build("dark")
                # the closing box: the card colour is used for nothing else
                self.assertIn(f"background:{mailkit.PALETTES['dark'].card}",
                              html)
                # and the same line closes the text part, above the footer
                closing = plain.split("\n\n--\n")[0].split("\n\n")[-1]
                import html as _h
                self.assertIn(_h.escape(closing), html)


class MailSentWithNoHouseholdInHandIsDark(unittest.TestCase):
    """Two mails go out with no household to ask: the signup invitation,
    and the link that finishes a signup for an address that exists
    unconfirmed — whose existing household may belong to someone else, so
    nothing of it may be read, its theme included."""

    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def test_they_are_dark_whatever_a_lookup_would_say(self):
        for name, (build, url, _ny) in mailfaces.fixed_dark().items():
            with self.subTest(mail=name):
                # the helpers are pinned to "light": a body that came out
                # light asked them
                plain, html = build("light")
                body = mailfaces.strip_images(html)
                self.assertIn(f"background:{DARK_BG}", body)
                self.assertNotIn(LIGHT_BG, body)
                self.assertEqual(mailfaces.hrefs(html).count(url), 1)
                self.assertIn(f"\n\n{url}\n", plain)

    def test_the_reclaim_mail_reads_no_household(self):
        from unittest import mock
        from oikonome.web import app as a
        with mock.patch.object(a, "_household_cfg") as cfg, \
                mock.patch.object(a, "_control_conn") as cc, \
                mock.patch.object(a.tenancy, "tenant_connect") as tc:
            mailfaces.fixed_dark()["finish creating your account"][0]("dark")
        cfg.assert_not_called()
        cc.assert_not_called()
        tc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
