"""A relay that refuses OUR mail says nothing about the people it was for.

The delivery record is one row per address, shared by the whole instance,
and it holds that person's scheduled mail until a send succeeds, which the
hold itself prevents. A rejected login or a refused From comes back for every
address in the sweep: read as a dead mailbox it would silence every household
on the instance, and keep them silent after the relay was repaired."""

import smtplib
import unittest
import uuid
from unittest import mock

from oikonome.notify import delivery
from oikonome.web import report

from .util import _ensure_db

SMTP = {"host": "relay.example.dev", "port": 587, "user": "u",
        "password": "p", "sender": "app@example.dev", "starttls": False,
        "no_verify": False, "configured": True}


def _addr() -> str:
    return f"relay-{uuid.uuid4().hex[:12]}@example.dev"


class RelayFaultTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        delivery.note_accepted()
        self.addCleanup(delivery.note_accepted)

    def _send(self, error, people=2):
        """A sweep's send to `people` addresses through a relay failing
        with `error(address)`; the addresses left marked."""
        to = [_addr() for _ in range(people)]
        for e in to:
            self.addCleanup(delivery.clear, e, reactivate=False)

        def deliver(msg, *a, **kw):
            raise error(msg["To"])
        with mock.patch.object(report, "_smtp_deliver", deliver), \
                mock.patch("oikonome.web.netguard.pinned_smtp_host",
                           side_effect=lambda h: h):
            out = report.send_each("s", "p", None, to, smtp=SMTP)
        self.assertEqual([r["ok"] for r in out], [False] * people)
        return delivery.failing(to), delivery.hold(to)[0], to

    def test_a_fault_of_the_relay_marks_nobody(self):
        def rcpt(code, text):
            return lambda to: smtplib.SMTPRecipientsRefused(
                {to: (code, text.replace("{}", to).encode())})
        faults = {
            "rejected login": lambda to: smtplib.SMTPAuthenticationError(
                535, b"5.7.8 Error: authentication failed"),
            "inactive relay account": lambda to:
                smtplib.SMTPAuthenticationError(
                    535, b"5.7.8 this account is inactive"),
            "refused From": lambda to: smtplib.SMTPSenderRefused(
                550, b"5.7.1 sender not allowed", "app@example.dev"),
            "refused greeting": lambda to: smtplib.SMTPConnectError(
                554, b"5.7.1 no service for you"),
            "refused hello": lambda to: smtplib.SMTPHeloError(
                550, b"5.7.1 bad name"),
            "no TLS": lambda to: smtplib.SMTPNotSupportedError(
                "STARTTLS extension not supported by server."),
            "relaying denied at the recipient": rcpt(
                554, "5.7.1 <{}>: Relay access denied"),
            "relaying denied, no status": rcpt(550, "relay not permitted"),
            "From refused at the recipient": rcpt(
                553, "5.7.1 <app@example.dev>: Sender address rejected: "
                     "not owned by user u"),
            "unknown sender domain": rcpt(
                550, "5.1.8 <app@example.dev>: Sender address rejected: "
                     "Domain not found"),
            "quota at the recipient": rcpt(
                554, "5.7.1 <{}>: Recipient address rejected: Policy "
                     "rejection: quota exceeded"),
            "message refused": lambda to: smtplib.SMTPDataError(
                554, b"5.7.1 message content rejected"),
            "suspended at the message": lambda to: smtplib.SMTPDataError(
                550, b"5.7.1 your server is inactive"),
            "over quota": lambda to: smtplib.SMTPDataError(
                550, b"5.4.5 Daily sending quota exceeded"),
            "not allowed to send as the From": lambda to:
                smtplib.SMTPDataError(
                    554, b"5.2.0 STOREDRV.Submission.Exception:"
                         b"SendAsDeniedException.MapiExceptionSendAsDenied; "
                         b"Failed to process message due to a permanent "
                         b"exception with message Cannot submit message."),
            "outbound spam": lambda to: smtplib.SMTPDataError(
                554, b"5.2.0 STOREDRV.Submission.Exception:"
                     b"OutboundSpamException; Failed to process message"),
            "submission quota": lambda to: smtplib.SMTPDataError(
                554, b"5.2.0 STOREDRV.Submission.Exception:"
                     b"SubmissionQuotaExceededException; Failed"),
            "unknown From domain": rcpt(
                550, "MAIL FROM domain does not exist"),
            "From rejected": rcpt(
                550, "5.1.0 From address rejected: not verified"),
            "greeting domain unknown": rcpt(
                550, "Domain example.dev does not exist (HELO)"),
            "login wanted": rcpt(550, "5.1.0 Authentication required"),
            "login wanted, address status": rcpt(
                550, "5.1.1 Authentication required"),
            "an address that reads as a status": rcpt(
                554, "Service unavailable; Client host [5.1.80.12] blocked"),
            "an address at the start": rcpt(
                554, "5.1.1.12 is not welcome here"),
            "our own From is inactive": lambda to: smtplib.SMTPDataError(
                550, b"The from address is an inactive address"),
            "daily recipient limit": lambda to: smtplib.SMTPDataError(
                550, b"5.1.90 Your message can't be sent because you've "
                     b"reached your daily limit for message recipients"),
            "too much mail for one mailbox": rcpt(
                550, "5.2.1 The user you are trying to contact is receiving "
                     "email at a rate that prevents additional messages"),
            "relay denied under an address status": rcpt(
                550, "5.4.1 <{}>: Relay Access Denied"),
        }
        for name, error in faults.items():
            with self.subTest(fault=name):
                marked, still_mailed, to = self._send(error)
                self.assertEqual(marked, set())
                self.assertEqual(still_mailed, to)

    def test_a_refusal_of_the_address_itself_still_marks_it(self):
        refusals = {
            "unknown user": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"5.1.1 user unknown")}),
            "no such domain": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"5.4.4 host not found")}),
            "domain takes no mail": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (556, b"5.1.10 null MX")}),
            "no status given": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"No such user here")}),
            "told after the message": lambda to: smtplib.SMTPDataError(
                550, b"5.1.1 the account does not exist"),
            "disabled mailbox": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"5.2.1 The email account that you tried to reach "
                           b"is inactive.")}),
            "not in the directory": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"5.4.1 Recipient address rejected: Access "
                           b"denied. AS(201806281)")}),
            "unknown to a relay's own list": lambda to:
                smtplib.SMTPRecipientsRefused({to: (
                    550, f"5.1.1 <{to}>: Recipient address rejected: User "
                         f"unknown in relay recipient table".encode())}),
            "an address that spells a sender": lambda to:
                smtplib.SMTPRecipientsRefused({to: (
                    550, b"5.1.1 <sender@example.dev>: User unknown")}),
            "status on every line": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, b"5.1.1 The email account that you tried to reach "
                           b"does not\n5.1.1 exist.")}),
            "no mailbox by that name": lambda to:
                smtplib.SMTPRecipientsRefused(
                    {to: (550, b"no mailbox here by that name")}),
            "invalid recipient": lambda to: smtplib.SMTPRecipientsRefused(
                {to: (550, f"Invalid recipient <{to}>".encode())}),
            "outlook.com, unknown mailbox": lambda to:
                smtplib.SMTPRecipientsRefused({to: (
                    550, b"5.5.0 Requested action not taken: mailbox "
                         b"unavailable (S2017062302)")}),
            "suppressed at the provider": lambda to: smtplib.SMTPDataError(
                406, b"You tried to send to recipient(s) that have been "
                     b"marked as inactive."),
        }
        for name, error in refusals.items():
            with self.subTest(refusal=name):
                marked, still_mailed, to = self._send(error)
                self.assertEqual(marked, set(to))
                self.assertEqual(still_mailed, [])

    def _same_words(self, n):
        return smtplib.SMTPRecipientsRefused(
            {f"p{n}": (550, f"5.1.1 <p{n}@example.dev>: no such user "
                            f"(queue 4F{n}A9)".encode())})

    def test_one_mailbox_after_another_in_the_same_words_is_about_us(self):
        """Whatever the words say: the marks already made are taken back and
        no more are made, so no wording this code misreads can silence the
        whole instance."""
        to = [_addr() for _ in range(6)]
        known = _addr()
        for e in (*to, known):
            self.addCleanup(delivery.clear, e, reactivate=False)
        delivery.record_failure(known, bounce_type="HardBounce",
                                provider_id="77")
        for n, e in enumerate((known, *to)):
            delivery.record_send_failure(e, self._same_words(n))
        self.assertEqual(delivery.failing([*to, known]), {known},
                         "only what was known before stays marked")

    def test_addresses_the_provider_lists_as_inactive_are_all_marked(self):
        to = [_addr() for _ in range(5)]
        for e in to:
            self.addCleanup(delivery.clear, e, reactivate=False)
            delivery.record_send_failure(e, smtplib.SMTPDataError(
                406, b"You tried to send to recipient(s) that have been "
                     b"marked as inactive."))
        self.assertEqual(delivery.failing(to), set(to))

    def test_dead_mailboxes_among_working_ones_are_each_marked(self):
        to = [_addr() for _ in range(4)]
        for n, e in enumerate(to):
            self.addCleanup(delivery.clear, e, reactivate=False)
            delivery.record_send_failure(e, self._same_words(n))
            delivery.note_accepted()
        self.assertEqual(delivery.failing(to), set(to))

    def test_one_dead_mailbox_refused_again_and_again_stays_marked(self):
        e = _addr()
        self.addCleanup(delivery.clear, e, reactivate=False)
        for n in range(5):
            delivery.record_send_failure(e, self._same_words(n))
        self.assertEqual(delivery.failing([e]), {e})


if __name__ == "__main__":
    unittest.main()
