"""A dump holds the sessions and phone tokens that were good when it was
taken. One revoked since (a stolen phone signed out, a password changed)
would work again after a restore, so a restore ends every session, phone
token, widget token, open reset link and pending second-factor removal it
brings back, before the app starts on them. Support access a household had
ended ends again too. A link that undoes a login-email change stays: after a
hijack it is the owner's only way back, and it still runs out on its own
clock. Script tokens stay, because
collectors run unattended on them; the operator is told."""

import re
import unittest
import uuid
from pathlib import Path

from oikonome.db import tenancy

from . import lifecycle_stub as ls
from .test_restore_and_reset_drop_only_the_named_database import _restore
from .util import _ensure_db

SCRIPT = (Path(__file__).resolve().parents[2] / "oikonome.sh").read_text()


def _sql() -> str:
    fn = re.search(r"^restore_sign_out_sql\(\) \{.*?^\}\n", SCRIPT,
                   re.M | re.S).group(0)
    r = ls.bash(fn + "restore_sign_out_sql")
    assert r.returncode == 0, r.stderr
    # a dump empties the search path, and this runs at its end
    return "SET LOCAL search_path = '';\n" + r.stdout


class SignedOutRowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def test_what_the_statement_ends_and_what_it_keeps(self):
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        with admin.transaction(force_rollback=True):
            tid, uid = uuid.uuid4(), uuid.uuid4()
            admin.execute("INSERT INTO tenants (id, name) VALUES (%s, 'T')",
                          (tid,))
            admin.execute(
                "INSERT INTO users (id, tenant_id, email, password_hash) "
                "VALUES (%s, %s, %s, 'x')", (uid, tid, f"{uid}@example.test"))
            h = str(uid)
            for q in (
                "INSERT INTO sessions (token_hash, user_id, tenant_id, "
                "expires_at) VALUES (%(h)s, %(u)s, %(t)s, now() + '1 day')",
                "INSERT INTO device_tokens (token_hash, user_id, tenant_id, "
                "expires_at) VALUES (%(h)s, %(u)s, %(t)s, now() + '1 day')",
                "INSERT INTO widget_tokens (token_hash, device_id, user_id, "
                "tenant_id) VALUES (%(h)s, %(u)s, %(u)s, %(t)s)",
                "INSERT INTO password_resets (user_id, token_hash, "
                "expires_at) VALUES (%(u)s, %(h)s, now() + '1 hour')",
                "INSERT INTO factor_resets (user_id, lands_at, "
                "cancel_token_hash) VALUES (%(u)s, now(), %(h)s)",
                "INSERT INTO support_consents (tenant_id, granted_by, "
                "expires_at) VALUES (%(t)s, %(u)s, now() + '1 day')",
                "INSERT INTO email_change_reverts (user_id, tenant_id, "
                "old_email, new_email, token_hash, expires_at) VALUES "
                "(%(u)s, %(t)s, 'a@example.test', 'b@example.test', %(h)s, "
                "now() + '1 day')",
                "INSERT INTO api_tokens (token_hash, tenant_id) "
                "VALUES (%(h)s, %(t)s)",
                "INSERT INTO invites (token_hash, tenant_id, expires_at) "
                "VALUES (%(h)s, %(t)s, now() + '1 day')",
                "INSERT INTO invites (token_hash, tenant_id, expires_at, "
                "used_at) VALUES ('used-' || %(h)s, %(t)s, "
                "now() + '1 day', now())",
            ):
                admin.execute(q, {"h": h, "u": uid, "t": tid})
            admin.execute(_sql())
            admin.execute("SET LOCAL search_path = public")

            def n(q):
                return admin.execute(q, (tid if "tenant_id" in q else uid,)
                                     ).fetchone()["n"]
            self.assertEqual(n("SELECT count(*) AS n FROM sessions "
                               "WHERE tenant_id=%s"), 0)
            for t in ("device_tokens", "widget_tokens"):
                self.assertEqual(n(f"SELECT count(*) AS n FROM {t} WHERE "
                                   "tenant_id=%s AND revoked_at IS NULL"), 0)
            self.assertEqual(n("SELECT count(*) AS n FROM password_resets WHERE "
                               "user_id=%s AND used_at IS NULL"), 0)
            self.assertEqual(n("SELECT count(*) AS n FROM factor_resets "
                               "WHERE user_id=%s"), 0)
            self.assertEqual(n("SELECT count(*) AS n FROM support_consents "
                               "WHERE tenant_id=%s AND revoked_at IS NULL"), 0)
            # the grant itself stays on record
            self.assertEqual(n("SELECT count(*) AS n FROM support_consents "
                               "WHERE tenant_id=%s"), 1)
            # an invite not used yet is a way in; a used one is the record
            self.assertEqual(n("SELECT count(*) AS n FROM invites "
                               "WHERE tenant_id=%s"), 1)
            self.assertEqual(n("SELECT count(*) AS n FROM invites "
                               "WHERE tenant_id=%s AND used_at IS NULL"), 0)
            self.assertEqual(n("SELECT count(*) AS n FROM email_change_reverts"
                               " WHERE user_id=%s AND used_at IS NULL"), 1)
            self.assertEqual(n("SELECT count(*) AS n FROM api_tokens WHERE "
                               "tenant_id=%s AND revoked_at IS NULL"), 1)

    def test_a_dump_from_before_these_tables_is_fine(self):
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        with admin.transaction(force_rollback=True):
            for t in ("widget_tokens", "factor_resets", "admin_sessions",
                      "support_consents", "invites"):
                admin.execute(f"ALTER TABLE {t} RENAME TO {t}_absent")
            admin.execute(_sql())


class RestoreOrderTests(unittest.TestCase):

    def test_the_load_itself_signs_everyone_out(self):
        # in one stream: a restore killed after the load, before a separate
        # step, would leave the old sessions good on a database that is whole
        r, log = _restore(self, healthy=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        load = log.split("LOAD-BEGIN")[1].split("LOAD-END")[0]
        self.assertLess(load.index("RESTORED-DUMP"),
                        load.index("DELETE FROM public.sessions"))
        self.assertIn("sign in again", r.stdout)

    def test_a_restore_that_is_undone_signs_nobody_out(self):
        r, log = _restore(self)            # the app never comes up
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("LIVE-SNAPSHOT", log.split("LOAD-BEGIN")[2])
        self.assertNotIn("DELETE FROM", log.split("LOAD-BEGIN")[2])


if __name__ == "__main__":
    unittest.main()
