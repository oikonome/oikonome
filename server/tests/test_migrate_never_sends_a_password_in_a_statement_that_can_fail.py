"""migrate keeps the database passwords out of the database server's log.

A server logs the text of every statement that fails. On a managed server
the migrating role is no superuser, so the step that names the superuser-only
attributes of the runtime admin role fails there on every start. A password in
that statement would put a login to every household's rows into the provider's
log each time, a rotated one included."""

import contextlib
import os
import unittest
import uuid
from unittest import mock

import psycopg
from psycopg.conninfo import make_conninfo

from oikonome.db import migrate

from . import util

ATTRS = "BYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE"


class _Sent:
    """The connection, noting every statement and how it ended."""

    def __init__(self, conn, refuse=None):
        self._conn, self.pgconn, self.refuse = conn, conn.pgconn, refuse
        self.ok, self.failed = [], []
        self.connection, self.adapters = conn, conn.adapters

    def execute(self, statement, *a):
        try:
            if self.refuse and self.refuse(statement):
                raise psycopg.errors.InternalError_("plain passwords only")
            out = self._conn.execute(statement, *a)
        except psycopg.Error as e:
            self.failed.append(f"{statement}\n{e}\n{e.diag.context}")
            raise
        self.ok.append(statement)
        return out


class RolePasswordTests(unittest.TestCase):
    def setUp(self):
        util._ensure_db()
        self.dsn = util._admin_dsn(util.TEST_DB)
        self.role = f"oikonome_pwlog_{uuid.uuid4().hex[:8]}"
        self.maker = f"oikonome_maker_{uuid.uuid4().hex[:8]}"
        self.sql = migrate.ADMIN_ROLE_SQL.replace("oikonome_admin", self.role)
        self.pw = f"fixture-{uuid.uuid4().hex}"
        with self._connect(self.dsn) as c:
            c.execute(f"CREATE ROLE {self.maker} LOGIN CREATEROLE "
                      f"PASSWORD 'maker'")
        self.addCleanup(self._drop)

    @staticmethod
    @contextlib.contextmanager
    def _connect(dsn, **kw):
        with psycopg.connect(make_conninfo(dsn, **kw), autocommit=True) as c:
            yield c

    def _drop(self):
        with self._connect(self.dsn) as c:
            c.execute(f"DROP ROLE IF EXISTS {self.role}")
            c.execute(f"DROP ROLE IF EXISTS {self.maker}")

    def _can_login(self, pw):
        try:
            with self._connect(self.dsn, user=self.role, password=pw):
                return True
        except psycopg.OperationalError:
            return False

    def test_a_managed_servers_expected_refusal_holds_no_password(self):
        with self._connect(self.dsn, user=self.maker,
                           password="maker") as conn:
            for pw in (self.pw, self.pw + "-rotated"):     # create, rotate
                sent = _Sent(conn)
                with self.assertRaises(
                        psycopg.errors.InsufficientPrivilege) as cm:
                    migrate._set_role(sent, self.sql, pw, attrs=ATTRS)
                self.assertNotIn("SCRAM", "".join(sent.failed))
                self.assertNotIn("PASSWORD", "".join(sent.failed))
                self.assertNotIn(pw, str(cm.exception))
                migrate._set_role(sent, self.sql, pw, attrs="")
                self.assertNotIn(pw, "".join(sent.ok + sent.failed))
                self.assertTrue(self._can_login(pw))

    def test_a_superusers_statements_hold_no_clear_text_either(self):
        with self._connect(self.dsn) as conn:
            sent = _Sent(conn)
            migrate._set_role(sent, self.sql, self.pw, attrs=ATTRS)
            self.assertNotIn(self.pw, "".join(sent.ok + sent.failed))
            self.assertTrue(conn.execute(
                "SELECT rolbypassrls FROM pg_roles WHERE rolname = %s",
                (self.role,)).fetchone()[0])
        self.assertTrue(self._can_login(self.pw))

    def test_a_provider_that_hashes_passwords_itself_still_gets_one(self):
        """The clear text is the last resort: sent only after the same
        statement was refused for the prepared password alone."""
        with self._connect(self.dsn) as conn:
            sent = _Sent(conn, refuse=lambda s: "SCRAM-SHA-256$" in s)
            migrate._set_role(sent, self.sql, self.pw, attrs="")
            self.assertNotIn(self.pw, "".join(sent.failed))
        self.assertTrue(self._can_login(self.pw))

    def test_a_password_no_provider_takes_is_not_quoted_in_the_error(self):
        with self._connect(self.dsn) as conn:
            sent = _Sent(conn, refuse=lambda s: "PASSWORD" in s)
            with self.assertRaises(RuntimeError) as cm:
                migrate._set_role(sent, self.sql, self.pw, attrs="")
            self.assertNotIn(self.pw, str(cm.exception))

    def test_migrate_sends_neither_password_in_clear(self):
        app, admin = f"app-{self.pw}", f"admin-{self.pw}"
        sent = []
        real = psycopg.Connection.execute

        def execute(conn, statement, *a, **kw):
            sent.append(str(statement))
            return real(conn, statement, *a, **kw)
        # both statements aimed at a role of this test's: the real ones are
        # shared by every suite on the server
        with mock.patch.object(psycopg.Connection, "execute", execute), \
                mock.patch.object(
                    migrate, "APP_ROLE_SQL", migrate.APP_ROLE_SQL.replace(
                        "oikonome_app", self.role)), \
                mock.patch.object(migrate, "ADMIN_ROLE_SQL", self.sql), \
                mock.patch.dict(os.environ, OIKONOME_APP_PASSWORD=app,
                                OIKONOME_ADMIN_PASSWORD=admin):
            migrate.run(self.dsn)
        self.assertTrue(any(self.role in s for s in sent))
        self.assertFalse([s for s in sent if self.pw in s])
        self.assertTrue(self._can_login(admin))


if __name__ == "__main__":
    unittest.main()
