"""Restore and reset drop exactly the database the app uses, and a restore
the app cannot start on is undone.

On an external server the database name from docker/.env is spliced into
DROP/CREATE DATABASE. The app's DSN uses that name literally and case-
sensitively; spliced unquoted, psql folds `Ledger` to `ledger` (another
instance's database on a shared cluster gets force-dropped while the app's
own survives) and a hyphenated name is a syntax error that makes every
restore and reset fail. A name that cannot be a plain identifier is
refused before anything is touched.

A restore drops the live database, loads the dump and starts the app. If
the app then never comes up (a migration that fails on an old dump), the
instance must not be left down on data nothing can run: it is rolled back
to the snapshot the restore took of the database it replaced.
"""

import gzip
import os
import signal
import subprocess
import time
import unittest

from . import lifecycle_stub as ls

EXT = ("COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
       "COMPOSE_FILE=compose.yaml:compose.external-db.yaml\n"
       "OIKONOME_DB_HOST=db.example.invalid\n")


class ExternalDatabaseNameTests(unittest.TestCase):

    def _reset(self, name_line: str, **knobs):
        t = ls.tempdir(self)
        inst = ls.stage(t, EXT + name_line + "\n")
        binp = ls.make_bin(t)
        log = t / "log"
        r = ls.bash(f'bash "{inst}/oikonome.sh" reset <<< reset',
                    env=ls.run_env(binp, log, **knobs))
        return r, (log.read_text() if log.exists() else ""), inst

    def test_banks_are_released_only_when_the_drop_can_happen(self):
        # released first and refused after, the ledger stays with every bank
        # connection in it dead
        for answer in ("f", "down"):
            with self.subTest(answer=answer):
                r, log, inst = self._reset(
                    "OIKONOME_DB_NAME=ledger", STUB_DROP_ALLOWED=answer,
                    STUB_APP_CONTAINER="acme-app-1")
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("--release-links", log)
                self.assertNotIn("compose down", log)
                self.assertTrue((inst / "docker" / ".env").exists())
        r, log, _inst = self._reset("OIKONOME_DB_NAME=ledger",
                                    STUB_APP_CONTAINER="acme-app-1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(log.index("--release-links"),
                        log.index("PSQLARG:DROP DATABASE"))

    def test_the_drop_names_the_database_exactly_as_written(self):
        r, log, _inst = self._reset("OIKONOME_DB_NAME=Ledger-Prod")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('PSQLARG:DROP DATABASE IF EXISTS "Ledger-Prod" WITH (FORCE);',
                      log)
        self.assertIn('PSQLARG:CREATE DATABASE "Ledger-Prod";', log)

    def test_a_name_that_is_not_a_plain_identifier_touches_nothing(self):
        r, log, inst = self._reset('OIKONOME_DB_NAME="x; DROP DATABASE y"')
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("DROP DATABASE", log)
        self.assertTrue((inst / "docker" / ".env").exists())
        self.assertFalse((inst / "install-ran").exists())


LOCAL = "COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"


def _restore(test, env_text=LOCAL, healthy=False, **knobs):
    t = ls.tempdir(test)
    inst = ls.stage(t, env_text)
    filler = ("CREATE TABLE t (x int);\n" * 80
              + "GRANT USAGE ON SCHEMA public TO oikonome_app;\n"
              "GRANT USAGE ON SCHEMA public TO oikonome_admin;\n")
    (inst / "backups" / "oikonome-old.sql.gz").write_bytes(
        gzip.compress(("RESTORED-DUMP\n" + filler).encode()))
    live = t / "live.sql"
    live.write_text("LIVE-SNAPSHOT\n" + filler)
    binp = ls.make_bin(t, no_sleep=True, curl_fails=True)
    if healthy:
        (binp / "curl").write_text("#!/bin/sh\nexit 0\n")
    log = t / "log"
    r = ls.bash(f'bash "{inst}/oikonome.sh" restore oikonome-old.sql.gz '
                '<<< restore',
                env=ls.run_env(binp, log, **{
                    "STUB_USERS": 2, "STUB_DUMP_FILE": live, **knobs}))
    return r, log.read_text()


class RestoreUndoneWhenTheAppWillNotStartTests(unittest.TestCase):

    def _assert_rolled_back(self, r, log):
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("rolled back", r.stdout)
        loads = log.split("LOAD-BEGIN")[1:]
        self.assertEqual(len(loads), 2, "expected the dump, then the rollback")
        self.assertIn("RESTORED-DUMP", loads[0])
        self.assertIn("LIVE-SNAPSHOT", loads[1])

    def test_a_start_that_fails_outright_is_rolled_back_too(self):
        # the run from a shell is under errexit: the failed `up` (a migrate
        # service that exits non-zero) must reach the rollback, not end the
        # script with the instance down on the restored data
        r, log = _restore(self, STUB_UP_FAIL_AT=2)
        self._assert_rolled_back(r, log)

    def test_the_replaced_database_is_put_back(self):
        r, log = _restore(self)
        self._assert_rolled_back(r, log)


class RestoreStartsFromABrokenDatabaseTests(unittest.TestCase):
    """Going back to the snapshot taken before an upgrade is what a restore
    is for, so it must run on a database the current code cannot start on:
    one its migration fails on, or one with no schema at all."""

    def test_a_database_that_fails_its_migration_can_be_replaced(self):
        r, log = _restore(self, healthy=True, STUB_MIGRATE_FAILS=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        loads = log.split("LOAD-BEGIN")[1:]
        self.assertEqual(len(loads), 1)
        self.assertIn("RESTORED-DUMP", loads[0])

    def test_a_database_with_no_schema_can_be_replaced(self):
        r, log = _restore(self, healthy=True, STUB_NO_USERS_TABLE=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("RESTORED-DUMP", log)

    def test_a_server_without_the_apps_roles_takes_the_dump(self):
        # a new data folder: only migrate creates the roles a dump grants to
        r, log = _restore(self, healthy=True, STUB_NO_ROLES=1,
                          STUB_NO_USERS_TABLE=1, STUB_DUMP_RC=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(log.index("ROLE:oikonome_admin"),
                        log.index("DROPSQL"))
        self.assertEqual(log.count("LOAD-BEGIN"), 1)

    def test_an_external_server_is_given_the_roles_too(self):
        _r, log = _restore(self, EXT, healthy=True)
        for role in ("oikonome_app", "oikonome_admin"):
            self.assertIn(
                f"PSQLARG:DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles "
                f"WHERE rolname = '{role}') THEN CREATE ROLE {role} NOLOGIN; "
                f"END IF; END $$;", log)

    def test_accounts_that_cannot_be_counted_are_never_taken_for_none(self):
        # no snapshot and no answer about what is there: the drop would
        # destroy the only copy of whatever it is
        r, log = _restore(self, healthy=True, STUB_NO_ANSWER=1,
                          STUB_DUMP_RC=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("refusing to drop", r.stdout)
        self.assertNotIn("DROPSQL", log)

    def test_a_refused_restore_leaves_the_app_running(self):
        # the refusal protects the data; the app and worker it stopped to
        # take the snapshot have to come back as well
        r, log = _restore(self, healthy=True, STUB_DUMP_RC=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("DROPSQL", log)
        stopped = log.index("ARGS: compose stop app worker")
        self.assertIn("ARGS: compose start app worker", log[stopped:])

    def test_roles_that_cannot_be_made_stop_the_restore_with_the_app_up(self):
        r, log = _restore(self, healthy=True, STUB_ROLE_RC=1)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("nothing was dropped", r.stdout)
        self.assertNotIn("DROPSQL", log)
        self.assertGreater(log.rfind("ARGS: compose start app worker"),
                           log.rfind("ARGS: compose stop app worker"))

    def test_a_server_whose_slots_the_app_holds_is_asked_again(self):
        r, log = _restore(self, healthy=True, STUB_NO_SLOTS=1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("RESTORED-DUMP", log)

    def test_an_interrupted_snapshot_leaves_no_file_and_the_app_up(self):
        t = ls.tempdir(self)
        inst = ls.stage(t, LOCAL)
        dump = "CREATE TABLE t (x int);\n" * 80
        (inst / "backups" / "oikonome-old.sql.gz").write_bytes(
            gzip.compress(dump.encode()))
        live = t / "live.sql"
        live.write_text(dump)
        log = t / "log"
        p = subprocess.Popen(
            ["bash", str(inst / "oikonome.sh"), "restore",
             "oikonome-old.sql.gz"],
            env=ls.run_env(ls.make_bin(t), log, STUB_USERS=2,
                           STUB_DUMP_FILE=live, STUB_DUMP_HANGS=1,
                           OIKONOME_ASSUME_YES=1),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and p.poll() is None and not (
                log.exists() and "DUMPING" in log.read_text()):
            time.sleep(0.02)
        os.killpg(p.pid, signal.SIGINT)      # what Ctrl-C sends
        out = p.communicate(timeout=30)[0]
        self.assertNotEqual(p.returncode, 0, out)
        self.assertEqual([f.name for f in (inst / "backups").iterdir()],
                         ["oikonome-old.sql.gz"])
        self.assertIn("ARGS: compose start app worker", log.read_text())
        self.assertNotIn("DROPSQL", log.read_text())

    def test_the_snapshot_being_restored_is_never_thinned_away(self):
        t = ls.tempdir(self)
        inst = ls.stage(t, LOCAL)
        dump = "CREATE TABLE t (x int);\n" * 80
        live = t / "live.sql"
        live.write_text(dump)
        then = time.time() - 60 * 86400
        olds = []
        for d in range(1, 9):
            f = (inst / "backups"
                 / f"oikonome-pre-upgrade-2026010{d}-010101.sql.gz")
            f.write_bytes(gzip.compress(dump.encode()))
            os.utime(f, (then, then))
            olds.append(f)
        binp = ls.make_bin(t, no_sleep=True)
        (binp / "curl").write_text("#!/bin/sh\nexit 0\n")
        (binp / "curl").chmod(0o755)
        r = ls.bash(f'bash "{inst}/oikonome.sh" restore {olds[0].name}',
                    env=ls.run_env(binp, t / "log", STUB_USERS=2,
                                   STUB_DUMP_FILE=live,
                                   OIKONOME_ASSUME_YES=1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([f.exists() for f in olds],
                         [True, False, False] + [True] * 5)


class BundledDatabaseNameTests(unittest.TestCase):
    """OIKONOME_DB_NAME only names an external database. The bundled
    postgres is always loaded and dumped as `oikonome`, so a value left
    over from an external setup must not make a restore drop another name
    while it loads into `oikonome`."""

    def test_a_leftover_name_does_not_redirect_the_bundled_drop(self):
        r, log = _restore(self, LOCAL + "OIKONOME_DB_NAME=Ledger\n")
        drops = [ln for ln in log.splitlines() if ln.startswith("DROPSQL:")]
        self.assertTrue(drops, r.stdout + r.stderr)
        for ln in drops:
            self.assertIn('DROP DATABASE IF EXISTS "oikonome"', ln)
            self.assertNotIn("Ledger", ln)
        self.assertIn("rolled back", r.stdout)


if __name__ == "__main__":
    unittest.main()
