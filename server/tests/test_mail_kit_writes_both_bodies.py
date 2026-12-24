"""One description of a mail yields both of its bodies.

The text part and the designed part are written from the same message, so
they cannot drift. What a sender passes is text: the kit escapes all of
it, so an account-supplied value (an inviter's address, an account name)
can never become markup. The designed body carries the button alone — no
sentence about the button not working and no address written out beneath
it; the address travels in the text part, on a line of its own.

The kit also owns the wrapper: a footer or a per-recipient section is
placed inside it by the kit, and a body with no designed part stays that
way.
"""
import os
import re
import unittest
from unittest import mock

from oikonome.notify import mailkit
from oikonome.notify.mailkit import Bullets, Message, bold, link

from . import mailfaces

URL = "https://oik.test/reset?token=a&b=<c>"


def _msg(**kw):
    base = dict(heading="Reset your password",
                paragraphs=["Someone asked to reset the password."],
                action=("Reset your password", URL),
                after=["The link is valid for 1 hour and works once."],
                not_you="If this wasn't you, ignore this mail.")
    base.update(kw)
    return Message(**base)


def _render(m, face, env=None):
    with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": "https://oik.test",
                                      "OIKONOME_SUPPORT_EMAIL": "",
                                      **(env or {})}):
        return mailkit.render(m, face)


class TheDesignedBody(unittest.TestCase):
    def test_the_button_stands_alone_and_the_address_is_not_written_out(self):
        _plain, html = _render(_msg(), "dark")
        body = mailfaces.strip_images(html)
        self.assertEqual(mailfaces.hrefs(body).count(URL), 1)
        import html as _h
        # once, as the target; never as visible text
        self.assertEqual(body.count(_h.escape(URL, quote=True)), 1)
        self.assertNotIn(">https://", body)
        button = re.search(r"<p[^>]*>(<a [^>]*>[^<]*</a>)</p>", body)
        self.assertIsNotNone(button, "the button is alone in its paragraph")
        self.assertIn(">Reset your password</a>", button.group(1))
        for said in ("not working", "does not open", "copy this address",
                     "paste"):
            self.assertNotIn(said, body.lower())

    def test_the_parts_come_in_one_order(self):
        _plain, html = _render(_msg(), "light")
        body = mailfaces.strip_images(html)
        order = [body.index(x) for x in (
            "Oikonome</span>", "<h2", "Someone asked", "padding:12px 22px",
            "valid for 1 hour", "If this wasn&#x27;t you",
            "Sent by Oikonome.")]
        self.assertEqual(order, sorted(order))

    def test_styles_are_inline_only(self):
        _plain, html = _render(_msg(), "dark")
        low = html.lower()
        for tag in ("<style", "<head", "<html", "<body", "<meta", "<script",
                    "@media", " class="):
            self.assertNotIn(tag, low)

    def test_everything_a_sender_passes_is_escaped(self):
        nasty = '<img src=x onerror=1> & "q"'
        m = Message(heading=nasty, paragraphs=[nasty, [bold(nasty),
                    link(nasty, "https://oik.test/a?x=1&y=\"2\"")],
                    Bullets([nasty, [bold(nasty)]])],
                    action=(nasty, URL), after=[nasty], not_you=nasty)
        _plain, html = _render(m, "dark")
        body = mailfaces.strip_images(html)
        self.assertNotIn("<img src=x", body)
        self.assertNotIn('onerror=1> & "q"', body)
        self.assertEqual(body.count("<img"), 1)        # the brand mark
        self.assertIn('href="https://oik.test/a?x=1&amp;y=&quot;2&quot;"',
                      body)

    def test_only_a_web_address_becomes_a_link(self):
        for bad in ("javascript:alert(1)", "data:text/html,x", "/reset?t=1",
                    "", None):
            m = _msg(action=("Go", bad), paragraphs=[[link("here", bad)]])
            _plain, html = _render(m, "dark")
            self.assertEqual(mailfaces.hrefs(html), ["https://oik.test/app/"],
                             bad)

    def test_transactional_mail_has_one_footer_line(self):
        _plain, html = _render(_msg(), "dark")
        self.assertEqual(html.count("Sent by Oikonome."), 1)
        self.assertNotIn("Questions:", html)
        plain, html = _render(_msg(), "dark",
                              {"OIKONOME_SUPPORT_EMAIL": "help@example.test"})
        self.assertIn("Sent by Oikonome. Questions: help@example.test", html)
        self.assertIn("Sent by Oikonome.\nQuestions: help@example.test",
                      plain)

    def test_household_mail_leaves_the_footer_to_the_unsubscribe_line(self):
        plain, html = _render(_msg(household=True), "dark")
        self.assertNotIn("Sent by Oikonome.", html)
        self.assertNotIn("Sent by Oikonome.", plain)


class TheTextBody(unittest.TestCase):
    def test_heading_sentences_label_then_the_address_on_its_own_line(self):
        plain, _html = _render(_msg(), "dark")
        self.assertEqual(plain, (
            "Reset your password\n\n"
            "Someone asked to reset the password.\n\n"
            "Reset your password:\n\n"
            f"{URL}\n\n"
            "The link is valid for 1 hour and works once.\n\n"
            "If this wasn't you, ignore this mail.\n\n"
            "--\nSent by Oikonome.\n"))

    def test_markup_reads_as_text(self):
        m = Message(heading="H", paragraphs=[
            ["Was changed to ", bold("p***@example.test"), ". See ",
             link("the page", "https://oik.test/app/x"), "."],
            Bullets(["one", ["two ", bold("three")]])])
        plain, _html = _render(m, "plain")
        self.assertIn("Was changed to p***@example.test. See the page: "
                      "https://oik.test/app/x.", plain)
        self.assertIn("  • one\n  • two three", plain)

    def test_the_plain_face_has_no_designed_body(self):
        plain, html = _render(_msg(), "plain")
        self.assertIsNone(html)
        self.assertEqual(plain, _render(_msg(), "dark")[0])
        self.assertEqual(plain, _render(_msg(), "light")[0])

    def test_an_unknown_face_is_dark(self):
        _plain, html = _render(_msg(), "sepia")
        self.assertIn(f"background:{mailkit.PALETTES['dark'].bg}", html)


class ThePalettes(unittest.TestCase):
    def test_light_is_the_web_apps_light_theme(self):
        import pathlib
        css = (pathlib.Path(__file__).resolve().parents[2] / "webapp" / "src"
               / "index.css").read_text()
        block = css.split(":root[data-theme=light]{", 1)[1].split("}", 1)[0]
        web = dict(re.findall(r"--([a-z-]+):(#[0-9a-f]{6})", block))
        p = mailkit.PALETTES["light"]
        self.assertEqual((p.bg, p.ink, p.mut, p.line, p.card, p.blue),
                         (web["bg"], web["ink"], web["mut"], web["line"],
                          web["card"], web["blue"]))

    def test_dark_is_what_the_reports_wear(self):
        from oikonome.web import todayview
        p = mailkit.PALETTES["dark"]
        v = todayview._VARS
        self.assertEqual((p.bg, p.ink, p.mut, p.line, p.card, p.blue),
                         (v["--bg"], v["--ink"], v["--mut"], v["--line"],
                          v["--card"], v["--blue"]))


class TheWrapperIsTheKits(unittest.TestCase):
    def test_a_section_and_a_footer_land_inside_in_order(self):
        _plain, html = _render(_msg(household=True), "light")
        html = mailkit.place_inside(html, "<p>SECTION</p>")
        html = mailkit.add_footer(html, ["Sent to x. ",
                                         link("Unsubscribe",
                                              "https://oik.test/u?t=1")])
        self.assertTrue(html.endswith("</div></div>"))
        inner = html[:-len("</div></div>")]
        self.assertLess(inner.index("SECTION"), inner.index("Unsubscribe"))
        self.assertLess(inner.index("If this wasn"), inner.index("SECTION"))
        # the footer takes the colours of the face it closes
        foot = inner[inner.index("Sent to x."):]
        self.assertIn(mailkit.PALETTES["light"].mut,
                      inner[inner.rindex("<p", 0, inner.index("Sent to x.")):])
        self.assertNotIn(mailkit.PALETTES["dark"].mut, foot)

    def test_a_body_the_kit_did_not_wrap_gets_it_appended(self):
        self.assertEqual(mailkit.place_inside("<p>x</p>", "<p>y</p>"),
                         "<p>x</p><p>y</p>")
        # a body that merely ends like a wrapper is not mistaken for one
        odd = "<div><div>x</div></div>"
        self.assertEqual(mailkit.place_inside(odd, "<p>y</p>"),
                         odd + "<p>y</p>")

    def test_no_designed_body_stays_none(self):
        self.assertIsNone(mailkit.place_inside(None, "<p>y</p>"))
        self.assertIsNone(mailkit.add_footer(None, ["x"]))

    def test_the_shell_escapes_its_heading_and_keeps_the_inner_markup(self):
        with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": ""}):
            html = mailkit.shell("A & B <c>", "<table><tr><td>1</td></tr>"
                                 "</table>", "dark")
        self.assertIn("A &amp; B &lt;c&gt;</h2>", html)
        self.assertIn("<table><tr><td>1</td></tr></table>", html)
        # no base that is safe in mail: the header is not a link
        self.assertNotIn("href", html)


if __name__ == "__main__":
    unittest.main()
