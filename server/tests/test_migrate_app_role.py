"""Rotating OIKONOME_APP_PASSWORD must take effect on an existing DB.

Every migrate ALTERs the role password to the env value (idempotent).
Creating the role only when absent is not enough: an operator changing
OIKONOME_APP_PASSWORD in docker/.env would restart into an app that cannot
log in (or, worse, keep the old password working forever).

The `oikonome_app` role is CLUSTER-global: on a scratch database server
every other test database, and every other test process, logs in as it
with the test password 'apppass'. So the rotation is proved on a role of
the test's own, through the same statement migrate.run sends, and the
shared role's password never changes.
"""

import contextlib
import os
import threading
import time
import unittest
import uuid
from unittest import mock

import psycopg

from oikonome.db import migrate

from . import util


def _can_login(pw: str, role: str = "oikonome_app") -> bool:
    dsn = f"postgresql://{role}:{pw}@127.0.0.1:5433/{util.TEST_DB}"
    try:
        with psycopg.connect(dsn, connect_timeout=3) as c:
            c.execute("SELECT 1")
        return True
    except psycopg.OperationalError:
        return False


class TestAppRolePasswordRotation(unittest.TestCase):
    def test_rotation_takes_effect_on_existing_database(self):
        util._ensure_db()          # database exists, role exists, schema applied
        admin_dsn = util._admin_dsn(util.TEST_DB)
        # a trust-auth cluster accepts ANY password — the negative assertion
        # below would be meaningless there, so detect it up front
        trust_auth = _can_login(f"definitely-wrong-{uuid.uuid4().hex}")
        # the shared role keeps its password the whole time; a watcher
        # logging in with it proves no other suite could have been refused
        stop = threading.Event()
        refused = []

        def watch():
            while not stop.is_set():
                if not _can_login("apppass"):
                    refused.append(time.monotonic())
                stop.wait(0.05)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        saved = os.environ.get("OIKONOME_APP_PASSWORD")
        try:
            os.environ["OIKONOME_APP_PASSWORD"] = "first"
            with _a_role_of_its_own() as role:
                migrate.run(admin_dsn)       # creates the role
                self.assertTrue(_can_login("first", role))
                rotated = f"rotated-{uuid.uuid4().hex[:12]}"
                os.environ["OIKONOME_APP_PASSWORD"] = rotated
                migrate.run(admin_dsn)       # the role exists: rotates it
                self.assertTrue(_can_login(rotated, role),
                                "rotated password must work after migrate")
                if not trust_auth:
                    self.assertFalse(_can_login("first", role),
                                     "old password must stop working")
        finally:
            stop.set()
            watcher.join(5)
            if saved is None:
                os.environ.pop("OIKONOME_APP_PASSWORD", None)
            else:
                os.environ["OIKONOME_APP_PASSWORD"] = saved
        self.assertEqual(refused, [],
                         "the shared app role was refused its password")


@contextlib.contextmanager
def _a_role_of_its_own():
    """migrate.run's own role statement, aimed at a role of this test's.

    The app role is CLUSTER-global: rotating it would refuse every other
    suite on the same server its connections for the length of the test.
    The statement migrate.run sends is the real one with only the role
    name changed, so the create-or-rotate logic under test is unchanged."""
    real = migrate.APP_ROLE_SQL
    assert real.count("oikonome_app") == 3, "the role statement changed shape"
    role = f"oikonome_rotation_{uuid.uuid4().hex[:8]}"
    admin_dsn = util._admin_dsn(util.TEST_DB)
    try:
        with mock.patch.object(migrate, "APP_ROLE_SQL",
                               real.replace("oikonome_app", role)):
            yield role
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as c:
            c.execute(f"DROP ROLE IF EXISTS {role}")


if __name__ == "__main__":
    unittest.main()
