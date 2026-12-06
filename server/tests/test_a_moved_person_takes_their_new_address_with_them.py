"""A household never learns where a person went after they left it.

Rows a household keeps can name a person by user id: who asked a recipient
onto the daily mail, who made a change, who set up a webhook. A user row
can move to another household, and its login address can change there.
Every reader the old household has — its export, the invitation page it
mailed out, its activity feed, its webhook list — may show what that
household already knew (the address it stored at the time) or nothing.
It never shows the address the person uses in their new household: that
is another household's user row.
"""
import io
import unittest
import uuid
import zipfile

from oikonome.db import tenancy
from oikonome.engine import activity
from oikonome.notify import recipient_invites, webhooks
from oikonome.sync import export

from .util import TEST_DB, _admin_dsn, make_db


def _addr(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}@example.dev"


class AMovedPersonTakesTheirNewAddressWithThem(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        self.before = _addr("was-here")
        self.after = _addr("lives-elsewhere")
        self.recipient = _addr("reader")
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            self.elsewhere = tenancy.create_tenant(
                admin, f"moved-{uuid.uuid4().hex[:8]}")
            self.uid = admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash, role, "
                "verified_at) VALUES (%s, %s, 'x', 'member', now()) "
                "RETURNING id", (self.tid, self.before)).fetchone()["id"]
        finally:
            admin.close()
        # what the person left behind in the household, each naming them
        self.token = recipient_invites.invite(
            self.tid, self.recipient, invited_by=self.uid)
        self.assertTrue(self.token)
        who = {"user_id": str(self.uid), "email": self.before}
        activity.record(self.conn, who, "setting", "changed",
                        label="daily mail")
        webhooks.create(self.conn, url="https://hooks.example.dev/in",
                        events=["sync.completed"], name="ledger",
                        created_by=self.before, created_by_user=self.uid)
        self.conn.commit()

    def _move_and_rename(self):
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            admin.execute(
                "UPDATE users SET tenant_id=%s, role='owner', email=%s "
                "WHERE id=%s", (self.elsewhere, self.after, self.uid))
        finally:
            admin.close()

    def _everything_the_household_reads(self) -> str:
        """Every member of the export, the invitation page's row, the
        activity feed and the webhook list, as one text."""
        parts = []
        with zipfile.ZipFile(io.BytesIO(export.build_zip(self.conn))) as z:
            for name in z.namelist():
                parts.append(z.read(name).decode("utf-8", "replace"))
        parts.append(repr(recipient_invites.lookup(self.token)))
        parts.append(repr(activity.list_activity(self.conn)))
        parts.append(repr(webhooks.list_hooks(self.conn)))
        return "\n".join(parts)

    def _invite_csv_row(self) -> str:
        with zipfile.ZipFile(io.BytesIO(export.build_zip(self.conn))) as z:
            text = z.read("recipient_invites.csv").decode()
        return next(ln for ln in text.splitlines()
                    if ln.startswith(self.recipient))

    def test_a_person_still_here_is_named_as_the_inviter(self):
        self.assertIn(self.before, self._invite_csv_row())
        self.assertEqual(
            recipient_invites.lookup(self.token)["invited_by_email"],
            self.before)

    def test_no_reader_shows_the_address_they_use_elsewhere(self):
        self._move_and_rename()
        self.assertFalse(
            self.after in self._everything_the_household_reads(),
            "the old household read the address the person uses elsewhere")

    def test_the_invitation_stands_with_nobody_named(self):
        self._move_and_rename()
        row = recipient_invites.lookup(self.token)
        self.assertIsNotNone(row, "the recipient's link still opens")
        self.assertIsNone(row["invited_by_email"])
        self.assertNotIn("@example.dev",
                         self._invite_csv_row().split(",", 1)[1])

    def test_the_feed_keeps_the_address_the_household_knew(self):
        self._move_and_rename()
        actors = {r["actor"] for r in
                  activity.list_activity(self.conn)["rows"]}
        self.assertIn(self.before, actors)


if __name__ == "__main__":
    unittest.main()
