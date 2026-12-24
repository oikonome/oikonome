"""The daily, monthly and yearly reports wear the household's face.

* A household whose theme is Light gets light reports: the light
  palette's background, and no colour of the dark palette anywhere in the
  copy a person receives — the report body, the "Needs you" section cut
  for their address, the unsubscribe footer, and the chart images. Dark,
  Auto and a household that never chose get the dark report.
* Every colour written into a style comes from the face's palette, so a
  colour typed into a template or a builder cannot survive in the other
  face.
* The mail is built once per send, in the one designed face the household
  has; when every recipient asked for plain text, neither the designed
  body nor a chart is built at all.
* The two lines that send the reader to the Accounts page link it, under
  an address fit to put in recurring mail.

The failure this guards is a report that keeps its own colours whatever
the household chose: dark cards on a light page, or pale text on white.
"""
import base64
import dataclasses
import datetime as dt
import io
import os
import re
import unittest
import uuid
from unittest import mock

from oikonome.db import tenancy
from oikonome.engine import bills, budget
from oikonome.jobs import worker
from oikonome.notify import email_prefs, mailact, mailkit, unsubscribe
from oikonome.sync import base as syncbase
from oikonome.web import emailchart, lens_email, report, todayview

from . import mailfaces
from .util import (TEST_DB, TODAY, _admin_dsn, add_bill, add_ledger_history,
                   add_txn, freeze_month, make_db, write_config)

BASE = mailfaces.BASE
SMTP = mailfaces.SMTP
DARK, LIGHT = mailkit.PALETTES["dark"], mailkit.PALETTES["light"]
_HEX = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")


def _hexes(pal) -> set[str]:
    return {v.lower() for v in dataclasses.asdict(pal).values()
            if isinstance(v, str) and v.startswith("#")}


# the colours only one face has: a value both palettes hold (white under a
# button label, the fill the web app does not theme) proves nothing
ONLY = {"dark": _hexes(DARK) - _hexes(LIGHT),
        "light": _hexes(LIGHT) - _hexes(DARK)}
OTHER = {"dark": "light", "light": "dark"}


def _style_colours(html: str) -> set[str]:
    """Every hex colour written into a style attribute."""
    out = set()
    for style in re.findall(r'style="([^"]*)"', html):
        out |= {h.lower() for h in _HEX.findall(style)}
    return out


def _images(html: str) -> list[bytes]:
    return [base64.b64decode(b) for b in re.findall(
        r'src="data:image/png;base64,([A-Za-z0-9+/=]+)"', html)]


def _rgb(hexv: str) -> tuple:
    return tuple(int(hexv[i:i + 2], 16) for i in (1, 3, 5))


def _corner(png: bytes) -> tuple:
    from PIL import Image
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((2, 2))


def _household(theme=None):
    """A budgeted household with a proposed bill and a charge nobody has
    filed (so the closing section has both kinds of button), an owner
    account, and spending in the month and the year the longer reports
    cover."""
    conn = make_db()
    tid = str(conn.execute(
        "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
    cfg = {"today_view": "detail"}
    if theme is not None:
        cfg["theme"] = theme
    write_config(conn, **cfg)
    add_ledger_history(conn, TODAY)
    first = TODAY.replace(day=1)
    add_bill(conn, "Rent", 2000.0, next_due=first, last_seen=first)
    add_bill(conn, "Paycheck Co", 5000.0, frequency="WEEKLY", interval=2,
             next_due=TODAY + dt.timedelta(days=2), income=True,
             last_seen=TODAY - dt.timedelta(days=12))
    add_txn(conn, TODAY, 42.50, "HARBOR GROCER", primary="FOOD_AND_DRINK")
    last = first - dt.timedelta(days=1)
    add_txn(conn, last.replace(day=9), 310.0, "HARBOR GROCER",
            primary="FOOD_AND_DRINK")
    add_txn(conn, last.replace(day=12), 1400.0, "CEDAR HARDWARE",
            primary="HOME_IMPROVEMENT")
    add_txn(conn, TODAY.replace(year=TODAY.year - 1, month=3, day=5),
            500.0, "HARBOR GROCER", primary="FOOD_AND_DRINK")
    freeze_month(conn, last.year, last.month)
    bills._insert_proposal(
        conn, pid=f"prop:{uuid.uuid4().hex[:12]}", kind="add",
        payee="Stream Co", amount=15.49, frequency="MONTHLY", interval=1,
        next_due=TODAY + dt.timedelta(days=9),
        evidence={"hits": 4, "cycle_days": 30})
    add_txn(conn, TODAY, 19.17, "CORNER STAND", primary=None,
            txn_id=f"t-{uuid.uuid4().hex[:8]}")
    owner = f"owner-{uuid.uuid4().hex[:6]}@example.test"
    admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
    try:
        admin.execute(
            "INSERT INTO users (tenant_id, email, password_hash, role, "
            "verified_at) VALUES (%s,%s,'h','owner',now())", (tid, owner))
    finally:
        admin.close()
    return conn, tid, owner


class _Reports(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.conn, self.tid, self.owner = _household()
        self.addCleanup(self.conn.close)
        self.d = report.gather(self.conn, TODAY)

    def copies(self, face) -> dict:
        """name -> the HTML one account holder receives, closed the way
        the sender closes it: their own section, then the footer."""
        out = {}
        for name, summary in (("daily", False), ("daily summary", True)):
            _s, plain, html = report.build(self.d, summary=summary, face=face)
            personal = worker._needs_you(self.conn, self.tid, self.d,
                                         face=face)
            plain, html = mailact.attach(plain, html, *personal(self.owner))
            out[name] = unsubscribe.decorate(plain, html, self.tid,
                                             self.owner)[1]
        _s, plain, html = lens_email.build_monthly(self.conn, TODAY,
                                                   face=face)
        out["monthly"] = unsubscribe.decorate(plain, html, self.tid,
                                              self.owner)[1]
        _s, plain, html = lens_email.build_yearly(self.conn, TODAY, face=face)
        out["yearly"] = unsubscribe.decorate(plain, html, self.tid,
                                             self.owner)[1]
        return out


class EachReportIsOneFaceThroughout(_Reports):
    def test_no_colour_of_the_other_face_survives(self):
        for face in ("light", "dark"):
            pal = mailkit.PALETTES[face]
            own = _hexes(pal)
            for name, html in self.copies(face).items():
                with self.subTest(face=face, mail=name):
                    text = mailfaces.strip_images(html)
                    self.assertIn(f"background:{pal.bg}", text)
                    for foreign in sorted(ONLY[OTHER[face]]):
                        self.assertNotIn(foreign, text.lower())
                    # and nothing typed in beside the palette
                    self.assertEqual(_style_colours(text) - own, set())
                    self.assertNotIn("var(--", text)
                    self.assertIn("Unsubscribe", text)
                    if name.startswith("daily"):
                        self.assertIn("Needs you", text)
                        self.assertIn("Confirm bill", text)
                        self.assertIn("mute ✕", text)

    def test_the_fixture_reaches_every_coloured_part(self):
        """The check above is only as good as what the mail under it
        draws: bars, pills, the strip, a chart and the closing section."""
        got = self.copies("light")
        used = set()
        for html in got.values():
            used |= _style_colours(mailfaces.strip_images(html))
        for role in ("bg", "ink", "mut", "line", "card", "blue", "hover",
                     "green", "red"):
            self.assertIn(getattr(LIGHT, role), used, role)
        for name in ("daily", "monthly", "yearly"):
            self.assertGreaterEqual(len(_images(got[name])), 2, name)

    def test_a_report_built_with_no_face_named_is_the_dark_one(self):
        self.assertEqual(report.build(self.d)[2],
                         report.build(self.d, face="dark")[2])
        self.assertEqual(lens_email.build_monthly(self.conn, TODAY)[2],
                         lens_email.build_monthly(self.conn, TODAY,
                                                  face="dark")[2])
        self.assertEqual(
            mailact.render(mailact.gather(self.conn, self.d), self.tid,
                           self.owner)[1],
            mailact.render(mailact.gather(self.conn, self.d), self.tid,
                           self.owner, face="dark")[1])

    def test_the_chart_images_sit_on_the_faces_card(self):
        for face in ("light", "dark"):
            card = _rgb(mailkit.PALETTES[face].card)
            got = self.copies(face)
            for name in ("daily", "monthly", "yearly"):
                # the first image is the brand mark; the rest are charts
                charts = _images(got[name])[1:]
                self.assertTrue(charts, name)
                for png in charts:
                    with self.subTest(face=face, mail=name):
                        self.assertEqual(_corner(png), card)


class TheChartIsDrawnPerFace(unittest.TestCase):
    def setUp(self):
        start = dt.date(2026, 9, 11)
        days = [(start + dt.timedelta(days=i)).isoformat() for i in range(60)]
        self.stmt = [(d, 3000 - 100 * i + (2500 if i >= 10 else 0)
                      - (6000 if i >= 40 else 0)) for i, d in enumerate(days)]
        self.now = [(d, v - 800) for d, v in self.stmt]
        self.slices = [("Bills", 4790.0, .8), ("GROCERIES", 812.0, .14),
                       ("Other", 380.0, .06)]

    def _colours(self, png):
        from PIL import Image
        img = Image.open(io.BytesIO(png)).convert("RGB")
        return {c for _, c in img.getcolors(maxcolors=1 << 16)}

    def test_the_cash_chart_differs_by_face_and_uses_its_inks(self):
        dark = emailchart.render(self.stmt, second=self.now, mark_x=40,
                                 mark_label="runs out")
        light = emailchart.render(self.stmt, second=self.now, mark_x=40,
                                  mark_label="runs out", face="light")
        self.assertNotEqual(dark, light)
        self.assertEqual(dark, emailchart.render(
            self.stmt, second=self.now, mark_x=40, mark_label="runs out",
            face="dark"))
        for png, pal in ((dark, DARK), (light, LIGHT)):
            self.assertEqual(_corner(png), _rgb(pal.card))
            colours = self._colours(png)

            def near(t):
                return any(sum(abs(a - b) for a, b in zip(c, t)) < 60
                           for c in colours)
            for role in ("blue", "amber", "red"):
                self.assertTrue(near(_rgb(getattr(pal, role))), role)

    def test_the_ring_differs_by_face_and_prints_in_its_ink(self):
        dark = emailchart.pie(self.slices)
        light = emailchart.pie(self.slices, face="light")
        self.assertNotEqual(dark, light)
        self.assertEqual(dark, emailchart.pie(self.slices, face="dark"))
        for png, pal in ((dark, DARK), (light, LIGHT)):
            self.assertEqual(_corner(png), _rgb(pal.card))
            self.assertIn(_rgb(pal.ink), self._colours(png))

    def test_an_unknown_face_draws_the_dark_chart(self):
        self.assertEqual(emailchart.pie(self.slices, face="plain"),
                         emailchart.pie(self.slices))


class TheLightPaletteIsTheWebAppsLightTheme(unittest.TestCase):
    def test_each_report_colour_is_the_web_value(self):
        import pathlib
        css = (pathlib.Path(__file__).resolve().parents[2] / "webapp" / "src"
               / "index.css").read_text()
        block = css.split(":root[data-theme=light]{", 1)[1].split("}", 1)[0]
        web = dict(re.findall(r"--([a-z-]+):(#[0-9a-f]{6})", block))
        for role in ("hover", "green", "amber", "red"):
            self.assertEqual(getattr(LIGHT, role), web[role], role)
        # the web's light theme prints the amber notice in its amber
        self.assertIn("--note-ink:var(--amber)", block)
        self.assertEqual(LIGHT.note_ink, web["amber"])

    def test_every_role_has_a_colour_in_both_faces(self):
        for pal in (DARK, LIGHT):
            for role, value in dataclasses.asdict(pal).items():
                self.assertRegex(value, r"^#[0-9a-f]{6}$", role)

    def test_the_inliner_resolves_every_variable_the_mail_uses(self):
        """A var() the face cannot resolve would reach the mail client as
        text it ignores, and the element would lose its colour."""
        for face in ("dark", "light"):
            css = "".join(todayview._CLASS_STYLES.values()) + "".join(
                todayview._ELEMENT_STYLES.values())
            self.assertNotIn("var(--", todayview._style(css, face))
            self.assertEqual(_HEX.findall(css), [],
                             "a class style carries its own colour")


class TheAccountsPageLinesLinkTheAccountsPage(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def _html(self, base):
        with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": base}):
            st = report.gather(self.conn, TODAY)
            return st, report.build(st)[2]

    def _asks(self, sentence, flag):
        st, html = self._html(BASE)
        self.assertTrue(st["runway"][flag])
        link = (f'<a href="{BASE}/app/accounts" style="color:inherit;'
                f'text-decoration:underline;">{sentence}</a>')
        self.assertIn(link, html)
        # no address fit for recurring mail: the words alone, as before
        for base in ("", "http://192.168.1.50:8042"):
            _st, html = self._html(base)
            self.assertIn(sentence, html)
            self.assertNotIn("/app/accounts", html)
            self.assertNotIn(f">{sentence}</a>", html)

    def test_set_todays_balance_links_accounts(self):
        self.conn.execute("DELETE FROM accounts")
        aid = syncbase.ensure_split_account(self.conn, "mint",
                                            "Everyday Checking")
        add_txn(self.conn, TODAY, 40.0, "HARBOR GROCER", account=aid)
        self._asks("Set today's checking balance on the Accounts page",
                   "balance_unreliable")

    def test_link_your_checking_account_links_accounts(self):
        self.conn.execute("DELETE FROM accounts WHERE id = 'chk'")
        self._asks("Link your checking account on the Accounts page",
                   "no_checking")


class TheSendBuildsOneFace(unittest.TestCase):
    """Through the scheduled send, from the household's stored settings."""

    def setUp(self):
        self.addCleanup(mock.patch.stopall)

    def _send(self, cadence, theme=None, plain=(), extra=()):
        conn, tid, owner = _household(theme)
        try:
            to = [owner, *extra]
            if plain:
                with budget.config_txn(conn) as cfg:
                    for a in plain:
                        email_prefs.set_pref(cfg, a, "plain", True, cap=5)
        finally:
            # the send opens its own connection; a test that sends several
            # times must not hold one per household while it does
            conn.close()
        sent = {}
        with mock.patch.object(report, "resolve_smtp", return_value=SMTP), \
                mock.patch.object(worker, "_recipients_detail",
                                  return_value=(to, to, False)), \
                mock.patch.object(worker, "_live_mail_route",
                                  return_value=(to, SMTP)), \
                mock.patch.object(
                    report, "send",
                    side_effect=lambda s, p, h, to, **k: sent.update(
                        {to[0]: (p, h)})), \
                mock.patch("oikonome.notify.delivery.failing",
                           return_value=set()), \
                mock.patch.object(emailchart, "render",
                                  wraps=emailchart.render) as chart, \
                mock.patch.object(emailchart, "pie",
                                  wraps=emailchart.pie) as ring, \
                mock.patch.object(todayview, "mail_shell",
                                  wraps=todayview.mail_shell) as shell, \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE}):
            worker.email_tenant(tid, send_it=True, cadence=cadence,
                                force_email=True)
        self.assertEqual(set(sent), set(to))
        self.drawn = chart.call_count + ring.call_count
        self.shells = shell.call_count
        return owner, sent

    def test_a_light_household_is_sent_light_reports(self):
        for cadence in ("daily", "monthly", "yearly"):
            with self.subTest(cadence=cadence):
                owner, sent = self._send(cadence, "light")
                html = mailfaces.strip_images(sent[owner][1])
                self.assertIn(f"background:{LIGHT.bg}", html)
                for foreign in sorted(ONLY["dark"]):
                    self.assertNotIn(foreign, html.lower())
                self.assertEqual(self.shells, 1)

    def test_dark_auto_and_never_chosen_are_sent_the_dark_report(self):
        for theme in (None, "dark", "auto", ""):
            for cadence in ("daily", "monthly"):
                with self.subTest(theme=theme, cadence=cadence):
                    owner, sent = self._send(cadence, theme)
                    html = mailfaces.strip_images(sent[owner][1])
                    self.assertIn(f"background:{DARK.bg}", html)
                    for foreign in sorted(ONLY["light"]):
                        self.assertNotIn(foreign, html.lower())

    def test_one_plain_reader_does_not_change_the_others_copy(self):
        guest = "guest@example.test"
        owner, sent = self._send("daily", "light", plain=[guest],
                                 extra=[guest])
        self.assertIsNone(sent[guest][1])
        self.assertIn(f"background:{LIGHT.bg}", sent[owner][1])
        self.assertEqual(self.shells, 1, "built once, in the theme's face")

    def test_all_plain_readers_cost_no_designed_body_and_no_chart(self):
        for cadence in ("daily", "monthly", "yearly"):
            with self.subTest(cadence=cadence):
                guest = "guest@example.test"
                owner, sent = self._send_all_plain(cadence, guest)
                self.assertIsNone(sent[owner][1])
                self.assertIsNone(sent[guest][1])
                self.assertEqual((self.shells, self.drawn), (0, 0))
                self.assertIn("/unsubscribe?token=", sent[owner][0])

    def _send_all_plain(self, cadence, guest):
        real = _household

        def both_plain(theme=None):
            conn, tid, owner = real(theme)
            with budget.config_txn(conn) as cfg:
                for a in (owner, guest):
                    email_prefs.set_pref(cfg, a, "plain", True, cap=5)
            return conn, tid, owner
        with mock.patch(f"{__name__}._household", side_effect=both_plain):
            return self._send(cadence, "light", extra=[guest])

    def test_the_text_mirror_is_the_same_whichever_face_was_built(self):
        conn, tid, owner = _household()
        self.addCleanup(conn.close)
        d = report.gather(conn, TODAY)
        texts = {face: report.build(d, face=face)[1]
                 for face in ("dark", "light", "plain")}
        self.assertEqual(texts["dark"], texts["light"])
        self.assertEqual(texts["dark"], texts["plain"])
        self.assertIsNone(report.build(d, face="plain")[2])
        self.assertIsNone(lens_email.build_monthly(conn, TODAY,
                                                   face="plain")[2])
        self.assertIsNone(lens_email.build_yearly(conn, TODAY,
                                                  face="plain")[2])


if __name__ == "__main__":
    unittest.main()
