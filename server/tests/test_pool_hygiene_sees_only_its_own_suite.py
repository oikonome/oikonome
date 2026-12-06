"""The pool-hygiene check names only this suite's own stuck backends.

`lock_order_util.stuck_backends` fails a test when a backend is left idle
inside a transaction (or idle holding an advisory lock), because a pooled
connection in that state hands its locks to the next borrower. One Postgres
server can carry several suites at once, each on its own database, and a
second process can run against the same database. A session of theirs is
not this suite's leak: a check that counted it would fail whichever test
happened to be looking. So the check reads only backends of this database
opened by this process (the suite names its connections through
PGAPPNAME, tests/__init__.py), and a stuck session of its own still fails
it.
"""

import time
import unittest

import psycopg

from oikonome.db import tenancy

from .lock_order_util import stuck_backends
from .util import TEST_DB, _admin_dsn, _ensure_db


def _idle_in_transaction(dsn: str, **kw) -> psycopg.Connection:
    conn = psycopg.connect(dsn, **kw)
    conn.execute("SELECT 1")          # opens a transaction and leaves it
    return conn


class PoolHygieneScopeTests(unittest.TestCase):
    def setUp(self):
        _ensure_db()
        self.observer = tenancy.admin_connect()
        self.addCleanup(self.observer.close)

    def _hold(self, dsn: str, **kw) -> int:
        conn = _idle_in_transaction(dsn, **kw)
        self.addCleanup(conn.close)
        self.addCleanup(conn.rollback)
        pid = conn.info.backend_pid
        # the server publishes the state when the statement ends; wait for
        # it rather than reading a session that is still "active"
        for _ in range(100):
            row = self.observer.execute(
                "SELECT state FROM pg_stat_activity WHERE pid = %s",
                (pid,)).fetchone()
            if row and row["state"] == "idle in transaction":
                break
            time.sleep(0.02)
        else:
            self.fail("the held session never showed idle in transaction")
        return pid

    def _named(self, pid: int) -> bool:
        return any(int(s.split()[0]) == pid
                   for s in stuck_backends(self.observer))

    def test_a_session_of_another_database_is_not_this_suites_leak(self):
        pid = self._hold(_admin_dsn("postgres"))
        self.assertFalse(self._named(pid))

    def test_another_process_on_the_same_database_is_not_this_suites_leak(self):
        pid = self._hold(_admin_dsn(TEST_DB),
                         application_name="another-suite")
        self.assertFalse(self._named(pid))

    def test_this_suites_own_stuck_session_still_fails_the_check(self):
        pid = self._hold(_admin_dsn(TEST_DB))
        self.assertTrue(self._named(pid))


if __name__ == "__main__":
    unittest.main()
