"""Shared pieces for the mail tests: every customer mail built here, as a
callable that returns its two bodies in a given face, with the address its
one button must open (None for a mail that asks for nothing)."""
import datetime as dt
import os
import re
from contextlib import ExitStack
from unittest import mock

BASE = "https://oik.test"
SMTP = {"configured": True, "host": "relay.example.test", "port": 587,
        "user": None, "password": None, "sender": "app@example.test"}
TID = "00000000-0000-4000-8000-000000000001"

_IMG = re.compile(r"data:image/png;base64,[A-Za-z0-9+/=]+")


def strip_images(html: str) -> str:
    """The body without the embedded brand mark, whose base64 could hold
    any run of characters a test looks for."""
    return _IMG.sub("IMG", html)


def hrefs(html: str) -> list[str]:
    import html as _h
    return [_h.unescape(u) for u in re.findall(r'href="([^"]*)"', html)]


def _delivered(deliver, args, face, *, kwargs=None, extra=()):
    """Run one `_deliver_*` with the relay and the face pinned, and return
    the bodies it handed to the sender."""
    from oikonome.web import app as appmod
    with ExitStack() as st:
        st.enter_context(mock.patch.object(appmod, "_smtp_for",
                                           return_value=SMTP))
        st.enter_context(mock.patch.object(appmod, "_login_face",
                                           return_value=face))
        st.enter_context(mock.patch.object(appmod, "_tenant_face",
                                           return_value=face))
        st.enter_context(mock.patch.object(appmod, "_security_fan_out"))
        st.enter_context(mock.patch.object(appmod, "DEV_MODE", False))
        st.enter_context(mock.patch("oikonome.web.report._env_smtp",
                                    return_value=SMTP))
        st.enter_context(mock.patch(
            "oikonome.web.spamdefense.recipient_blocked",
            return_value=False))
        st.enter_context(mock.patch(
            "oikonome.web.spamdefense.check",
            return_value={"blocked": False}))
        for cm in extra:
            st.enter_context(cm)
        send = st.enter_context(mock.patch("oikonome.web.report.send"))
        st.enter_context(mock.patch.dict(
            os.environ, {"OIKONOME_BASE_URL": BASE,
                         "OIKONOME_SUPPORT_EMAIL": ""}))
        deliver(*args, **(kwargs or {}))
    assert send.call_count == 1, send.call_count
    return send.call_args.args[1], send.call_args.args[2]


def _rendered(message, face):
    from oikonome.notify import mailkit
    with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE,
                                      "OIKONOME_SUPPORT_EMAIL": ""}):
        return mailkit.render(message, face)


def builders() -> dict:
    """name -> (build(face) -> (plain, html), action url or None, whether
    the mail closes with a line for the person who did not ask)."""
    from oikonome.jobs import link_alert, unverified, worker
    from oikonome.notify import account_mail, recipient_invites
    from oikonome.web import api_continuity, api_settings
    from oikonome.web import app as a
    when = dt.datetime(2031, 3, 4, tzinfo=dt.timezone.utc)
    to = "pat@example.test"

    def sent_receipt(face):
        with mock.patch.object(account_mail, "send") as send, \
                mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE,
                                             "OIKONOME_SUPPORT_EMAIL": ""}):
            account_mail.account_deleted(to, extra_plain="\n\nOne more "
                                         "thing to cancel yourself.",
                                         face=face)
        return send.call_args.args[2], send.call_args.args[3]

    def alert(face):
        with mock.patch.dict(os.environ, {"OIKONOME_BASE_URL": BASE}):
            _, plain, html = link_alert.build_alert(
                [{"name": "Example Bank", "old": "ok",
                  "new": "error:ITEM_LOGIN_REQUIRED"}], face)
        return plain, html

    return {
        "sign-in help": (
            lambda f: _delivered(a._deliver_unlock, (to, "tok1"), f),
            f"{BASE}/unlock?token=tok1", True),
        "password reset": (
            lambda f: _delivered(a._deliver_reset, (to, "tok2"), f),
            f"{BASE}/reset?token=tok2", True),
        "welcome": (
            lambda f: _delivered(a._deliver_welcome, (to, "tok3"), f),
            f"{BASE}/reset?token=tok3", True),
        "security change": (
            lambda f: _delivered(a._deliver_security_notice,
                                 (to, TID, "password"), f),
            None, True),
        "sign-in email changed, with the way back": (
            lambda f: _delivered(a._deliver_email_change_notice,
                                 ("old@example.test", to, TID, "tok4"), f),
            f"{BASE}/account/email-revert?token=tok4", False),
        "sign-in email changed, no way back": (
            lambda f: _delivered(a._deliver_email_change_notice,
                                 ("old@example.test", to, TID, None), f),
            None, False),
        "sign-in email changed back": (
            lambda f: _delivered(a._deliver_email_reverted_notice,
                                 (to, TID), f),
            None, True),
        "second factor removed": (
            lambda f: _delivered(a._deliver_factor_cleared_notice, (to,), f),
            f"{BASE}/forgot", True),
        "account recovery requested": (
            lambda f: _delivered(a._deliver_factor_reset_notice,
                                 (to, TID, when, "tok5"), f),
            f"{BASE}/recover/cancel?token=tok5", False),
        "confirm email": (
            lambda f: _rendered(a._verification_message(
                f"{BASE}/verify-email?token=tok6"), f),
            f"{BASE}/verify-email?token=tok6", True),
        "confirm new sign-in email": (
            lambda f: _delivered(a._deliver_email_change_confirm,
                                 (to, "tok7", TID), f),
            f"{BASE}/account/email-change?token=tok7", True),
        "summary invitation": (
            lambda f: _delivered(
                a._deliver_recipient_invite, (to, "tok8", TID),
                f, kwargs={"inviter": "sam@example.test", "smtp": SMTP,
                           "resolved": True, "face": f}),
            f"{BASE}/recipient-invite?token=tok8", True),
        "household invitation": (
            lambda f: _rendered(a._household_invite_message(
                f"{BASE}/app/invite?token=tok9", "sam@example.test"), f),
            f"{BASE}/app/invite?token=tok9", True),
        "delivery check": (
            lambda f: _rendered(recipient_invites._delivery_check_message(
                "sam@example.test"), f),
            None, True),
        "account deleted": (sent_receipt, None, False),
        "confirm reminder": (
            lambda f: _rendered(unverified._reminder_message(
                f"{BASE}/verify-email?token=tokA", when, when), f),
            f"{BASE}/verify-email?token=tokA", True),
        "frozen, will be deleted": (
            lambda f: _rendered(unverified._final_message(
                f"{BASE}/verify-email?token=tokB", when), f),
            f"{BASE}/verify-email?token=tokB", True),
        "test email": (
            lambda f: _rendered(api_settings.relay_test_message(), f),
            None, False),
        "continuity packet": (
            lambda f: _rendered(api_continuity.packet_message(
                "sam@example.test"), f),
            None, False),
        "source failed over": (
            lambda f: _rendered(worker.failover_message(
                ["Checking: primary source is down — showing Backup "
                 "instead"], BASE), f),
            f"{BASE}/app/accounts", False),
        "savings goal update": (
            lambda f: _rendered(worker.savings_message(
                ["Holiday fund reached 50%"]), f),
            None, False),
        "collector quiet, account holder": (
            lambda f: _rendered(worker.collector_message(
                ["Brokerage — last push 3.0 days ago (expected every "
                 "24h)"], BASE, True), f),
            f"{BASE}/app/doctor", False),
        "collector quiet, no account": (
            lambda f: _rendered(worker.collector_message(
                ["Brokerage — last push 3.0 days ago (expected every "
                 "24h)"], BASE, False), f),
            None, False),
        "connection needs attention": (
            alert, f"{BASE}/app/accounts", False),
    }


# The two fixed-face mails: sent with no household in hand, or with one
# that must not be read.
def fixed_dark() -> dict:
    from oikonome.web import app as a
    to = "pat@example.test"
    return {
        "finish creating your account": (
            lambda f: _delivered(a._deliver_reclaim, (to, "tokC"), f),
            f"{BASE}/signup/reclaim?token=tokC", True),
        "signup invite": (
            lambda f: _delivered(a._deliver_invite,
                                 (to, "/signup?invite=tokD"), f),
            f"{BASE}/signup?invite=tokD", True),
    }
