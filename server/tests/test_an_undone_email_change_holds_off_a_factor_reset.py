"""An account whose login address was just put back by the undo link does
not take a factor-clearing reset request for a while.

The undo says the account was in someone else's hands a moment ago. The
undo itself deliberately leaves every factor in place, so reading the
restored inbox is not enough to own the account; the cooling-off reset is
the one road where inbox control plus a quiet week clears them all, and
asked for in the days right after a hijack it would hand back exactly what
the undo kept. So the undo stamps `users.reverted_at`, and while that is
inside the hold the request is refused with a reply that names the window.

Pinned here: the undo writes the stamp; a request inside the hold is
refused, starts no clock and tells no channel; one past the hold goes
through; an account never undone is untouched.
"""

import datetime as dt
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.auth import email_revert, factor_reset, invites, posture
from oikonome.auth import reset as reset_mod
from oikonome.db import tenancy

from .util import _ensure_db

PW = "correct-horse-battery"


class AnUndoneEmailChangeHoldsOffAFactorReset(unittest.TestCase):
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
        self.client = TestClient(self.appmod.app)
        admin = tenancy.admin_connect()
        admin.autocommit = True
        self.addCleanup(admin.close)
        self.admin = admin
        self.tid = tenancy.create_tenant(admin,
                                         f"undo-{uuid.uuid4().hex[:8]}")
        self.old = f"owner-{uuid.uuid4().hex[:6]}@example.dev"
        self.moved = f"elsewhere-{uuid.uuid4().hex[:6]}@example.dev"
        from oikonome.auth import passwords
        self.uid = admin.execute(
            "INSERT INTO users (tenant_id, email, password_hash, totp_secret) "
            "VALUES (%s,%s,%s,'JBSWY3DPEHPK3PXP') RETURNING id",
            (self.tid, self.moved,
             passwords.hash_password(PW))).fetchone()["id"]
        for name in ("_deliver_factor_reset_notice", "_deliver_reset",
                     "_deliver_email_reverted_notice"):
            p = mock.patch.object(self.appmod, name)
            setattr(self, name.strip("_"), p.start())
            self.addCleanup(p.stop)

    def _undo(self):
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        r = self.client.post("/account/email-revert", data={"token": token})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._row()["email"], self.old)

    def _row(self):
        return self.admin.execute(
            "SELECT email, reverted_at FROM users WHERE id=%s",
            (self.uid,)).fetchone()

    def _ask(self):
        return self.client.post(
            "/recover", data={"token": reset_mod.create_reset(self.admin,
                                                              self.uid)})

    def test_the_undo_records_when_it_happened(self):
        self.assertIsNone(self._row()["reverted_at"])
        self._undo()
        stamp = self._row()["reverted_at"]
        self.assertIsNotNone(stamp)
        self.assertLess(dt.datetime.now(dt.timezone.utc) - stamp,
                        dt.timedelta(minutes=1))

    def test_a_request_inside_the_hold_is_refused_and_names_the_window(self):
        self._undo()
        r = self._ask()
        self.assertEqual(r.status_code, 403, r.text)
        # the person asked from a page, so the page carries the reason
        self.assertIn("text/html", r.headers["content-type"])
        self.assertIn(f"{posture.REVERT_HOLD.days} days", r.text)
        # nothing started, nobody told
        self.assertIsNone(factor_reset.pending(self.admin, self.uid))
        self.deliver_factor_reset_notice.assert_not_called()

    def test_the_refusal_holds_on_the_module_door_too(self):
        # whatever door asks, the clock refuses: not only the page route
        self._undo()
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as cm:
            factor_reset.request(self.admin, self.uid)
        self.assertEqual(cm.exception.detail["error"], "recently_reverted")
        self.assertIsNone(factor_reset.pending(self.admin, self.uid))

    def test_a_request_past_the_hold_goes_through(self):
        self._undo()
        self.admin.execute(
            "UPDATE users SET reverted_at = now() - %s WHERE id=%s",
            (posture.REVERT_HOLD + dt.timedelta(days=1), self.uid))
        r = self._ask()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Recovery requested", r.text)
        self.assertIsNotNone(factor_reset.pending(self.admin, self.uid))
        self.deliver_factor_reset_notice.assert_called_once()

    def test_an_account_never_undone_asks_as_before(self):
        self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                           (self.old, self.uid))
        self.assertIsNone(self._row()["reverted_at"])
        r = self._ask()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Recovery requested", r.text)
        self.assertIsNotNone(factor_reset.pending(self.admin, self.uid))


class AnUndoneEmailChangeTakesTheInvitesBack(
        AnUndoneEmailChangeHoldsOffAFactorReset):
    """Whoever moved the address held the owner's account until the undo,
    and an invite they minted from it is a way back in that signing every
    device out does not reach. So the undo cancels the pending invites and
    removes the members who joined through this owner's since the change.
    It is only as strong as reading the old inbox, so it reaches no further
    than the change: the people who were there before it stay."""

    def _join(self):
        email = f"m-{uuid.uuid4().hex[:8]}@example.dev"
        token = invites.create(self.admin, self.tid, self.uid, role="member",
                               label=email)["token"]
        return email, invites.claim(self.admin, token, email, PW)["user_id"]

    def _exists(self, uid):
        return self.admin.execute("SELECT 1 FROM users WHERE id=%s",
                                  (uid,)).fetchone() is not None

    def _put_back(self, token):
        r = self.client.post("/account/email-revert", data={"token": token})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._row()["email"], self.old)

    def test_a_pending_invite_can_no_longer_be_claimed(self):
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        email = f"later-{uuid.uuid4().hex[:8]}@example.dev"
        invite = invites.create(self.admin, self.tid, self.uid,
                                role="member", label=email)["token"]
        self._put_back(token)
        self.assertIsNone(self.admin.execute(
            "SELECT 1 FROM invites WHERE token_hash=%s",
            (invites._h(invite),)).fetchone())

    def test_only_members_who_joined_since_the_change_are_removed(self):
        _, before = self._join()
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        email, since = self._join()
        self._put_back(token)
        self.assertFalse(self._exists(since))
        self.assertTrue(self._exists(before))
        # and the owner is told who went
        from oikonome.notify import outbound_pause
        rec = outbound_pause.paused(self.admin.execute(
            "SELECT config FROM tenant_settings WHERE tenant_id=%s",
            (self.tid,)).fetchone()["config"])
        self.assertEqual([m["email"] for m in rec["removed_members"]],
                         [email])
        self.assertEqual(rec["reason"], outbound_pause.ROTATION)

    def test_the_page_says_members_are_removed_when_they_are(self):
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        page = " ".join(self.client.get(
            "/account/email-revert", params={"token": token}).text.split())
        self.assertIn("removes members who joined through its invitations "
                      "since the change was asked for", page)

    def test_a_member_the_undo_leaves_is_still_known_to_the_reset(self):
        """The undo removes only who joined since the change; the reset it
        mails reaches further back, and knows an invitee by the claimed
        invite. The undo must not take that sign away — and a claim caught
        between its burn and its insert must still find its invite gone."""
        _, just_before = self._join()
        inflight = invites.create(self.admin, self.tid, self.uid,
                                  role="member", label="mid@example.dev"
                                  )["token"]
        self.admin.execute("UPDATE invites SET used_at=now() "
                           "WHERE token_hash=%s", (invites._h(inflight),))
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        self._put_back(token)
        self.assertTrue(self._exists(just_before))
        self.assertIsNone(self.admin.execute(
            "SELECT 1 FROM invites WHERE token_hash=%s",
            (invites._h(inflight),)).fetchone())
        reset_mod.revoke_everything(self.admin, self.uid)
        self.assertFalse(self._exists(just_before))

    def _time_passes(self, hours):
        """The clock moves on: everything stamped so far is older."""
        for sql in (
                "UPDATE email_change_reverts SET created_at = created_at - "
                "make_interval(secs => 3600 * %s), expires_at = expires_at - "
                "make_interval(secs => 3600 * %s) WHERE user_id = %s",
                "UPDATE users SET created_at = created_at - "
                "make_interval(secs => 3600 * %s) WHERE tenant_id = %s",
                "UPDATE invites SET used_at = used_at - "
                "make_interval(secs => 3600 * %s) WHERE tenant_id = %s"):
            self.admin.execute(sql, (
                *[hours] * sql.count("3600 * %s"),
                self.uid if "reverts" in sql else self.tid))

    def test_an_older_link_to_the_same_address_does_not_reach_further(self):
        # the owner moved away and back before, using neither link; the
        # new link keeps the first one's place in line, but what it undoes
        # is the newest change, and only that
        for name, since_first, since_join in (
                ("the older links expired", 24 * 140, 24 * 60),
                ("the older links are still live", 24, 24)):
            with self.subTest(name):
                self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                                   (self.moved, self.uid))
                email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
                email_revert.create(self.admin, self.uid, self.moved,
                                    self.old)
                self._time_passes(since_first)
                _, before = self._join()
                self._time_passes(since_join)
                token = email_revert.create(self.admin, self.uid, self.old,
                                            self.moved)
                self._time_passes(5)
                _, since = self._join()
                self._put_back(token)
                self.assertTrue(self._exists(before))
                self.assertFalse(self._exists(since))

    def test_an_expired_link_gives_its_place_to_nobody(self):
        """The owner left an address long ago. Someone holding it takes the
        account through it: their link, to that address, must not stand
        ahead of the owner's live one, or spending it would burn the
        owner's."""
        gone = f"gone-{uuid.uuid4().hex[:6]}@example.dev"
        email_revert.create(self.admin, self.uid, gone, self.old)
        self._time_passes(24 * 90)
        owners = email_revert.create(self.admin, self.uid, self.old, gone)
        self._time_passes(1)
        theirs = email_revert.create(self.admin, self.uid, gone, self.moved)
        self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                           (self.moved, self.uid))
        r = email_revert.lookup(self.admin, theirs)
        self.assertTrue(email_revert.spend(self.admin, r["id"]))
        email_revert.burn_later(self.admin, r["id"])
        self.assertIsNotNone(email_revert.lookup(self.admin, owners))

    def _move(self, to):
        """One change of address, as the change door leaves it: the
        account on `to`, and the link mailed to the address it left."""
        left = self._row()["email"]
        token = email_revert.create(self.admin, self.uid, left, to)
        self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                           (to, self.uid))
        return token

    def _spend(self, token):
        return self.client.post("/account/email-revert",
                                data={"token": token}).status_code

    def _hijack(self):
        self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                           (self.old, self.uid))
        return (f"held-{uuid.uuid4().hex[:6]}@example.dev",
                f"third-{uuid.uuid4().hex[:6]}@example.dev")

    def test_waiting_out_the_owners_link_does_not_put_theirs_first(self):
        # there and back, then there again once the owner's first link has
        # run out while the hijacker's own is still good
        held, third = self._hijack()
        self._move(held)
        self._time_passes(1)
        self._move(self.old)
        self._time_passes(71.5)
        owners = self._move(held)
        theirs = self._move(third)
        self.assertEqual(self._spend(owners), 200)
        self.assertEqual(self._spend(theirs), 400)
        self.assertEqual(self._row()["email"], self.old)

    def test_a_link_kept_fresh_for_days_does_not_outrank_the_owners(self):
        # the hijacker renews their own link over and over, long after the
        # owner's first one ran out: it still holds the place it began with
        held, third = self._hijack()
        self._move(held)
        self._time_passes(1)
        self._move(self.old)
        for _ in range(3):
            self._time_passes(48)
            self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                               (held, self.uid))
            self._move(third)
        self.admin.execute("UPDATE users SET email=%s WHERE id=%s",
                           (self.old, self.uid))
        owners = self._move(held)
        theirs = self._move(third)
        self.assertEqual(self._spend(owners), 200)
        self.assertEqual(self._spend(theirs), 400)
        self.assertEqual(self._row()["email"], self.old)

    def test_a_hijacker_undoing_first_leaves_the_owners_link_good(self):
        held, third = self._hijack()
        self._move(held)
        self._time_passes(1)
        self._move(self.old)
        self._time_passes(71.5)
        owners = self._move(held)
        theirs = self._move(third)
        self.assertEqual(self._spend(theirs), 200)
        self.assertEqual(self._row()["email"], held)
        self.assertEqual(self._spend(owners), 200)
        self.assertEqual(self._row()["email"], self.old)

    def test_a_zero_window_still_cancels_the_invites_and_removes_nobody(self):
        token = email_revert.create(self.admin, self.uid, self.old,
                                    self.moved)
        _, since = self._join()
        invites.create(self.admin, self.tid, self.uid, role="member",
                       label="later@example.dev")
        with mock.patch.dict(os.environ, {
                "OIKONOME_RECOVERY_MEMBER_WINDOW_DAYS": "0"}):
            page = self.client.get("/account/email-revert",
                                   params={"token": token}).text
            self._put_back(token)
        self.assertIn("pending invitations", page)
        self.assertNotIn("removes members", page,
                         "promised a removal that is turned off")
        self.assertTrue(self._exists(since))
        self.assertIsNone(self.admin.execute(
            "SELECT 1 FROM invites WHERE created_by=%s AND used_at IS NULL",
            (self.uid,)).fetchone())


# the hold's own tests run once, in the class they belong to
for _name in [n for n in vars(AnUndoneEmailChangeHoldsOffAFactorReset)
              if n.startswith("test_")]:
    setattr(AnUndoneEmailChangeTakesTheInvitesBack, _name, None)
del _name


if __name__ == "__main__":
    unittest.main()
