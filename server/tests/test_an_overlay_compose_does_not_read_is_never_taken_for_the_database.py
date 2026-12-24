"""docker/.env can name the external-database overlay while compose does not
use it: podman-compose reads COMPOSE_FILE from the environment alone. The app
then runs on the bundled database and the whole ledger is in the install
folder, so no script may act as if it were safe on another server.

What decides is what compose renders and what the running app was started
on, never the setting by itself. An instance already in this state keeps
running on the database it has; it is not moved, and not deleted either.
"""

import gzip
import shutil
import unittest

from . import lifecycle_stub as ls

KEY = "A" * 43 + "="
NAMED = ("COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
         f"OIKONOME_MASTER_KEY={KEY}\n"
         "POSTGRES_PASSWORD=x\nOIKONOME_APP_PASSWORD=x\n"
         "OIKONOME_ADMIN_PASSWORD=x\nREDIS_PASSWORD=x\n"
         "COMPOSE_FILE=compose.yaml:compose.external-db.yaml\n"
         "OIKONOME_DB_HOST=db.example.test\nOIKONOME_DB_NAME=ledger\n")
# big enough, compressed, to pass for a real dump
DUMP = "".join(f"CREATE TABLE t{i * 7919 % 99991} (x int);\n" for i in range(900))

# compose leaves the overlay out / the app has run / it is on the bundled one
IGNORED = {"STUB_RENDER": "bundled", "STUB_APP_ON": "bundled",
           "STUB_APP_CONTAINER": "acme-app-1"}
# started with COMPOSE_FILE exported, and managed now from a shell without it
MISMATCH = {"STUB_RENDER": "bundled", "STUB_APP_ON": "external",
            "STUB_APP_CONTAINER": "acme-app-1"}
# the setting was just added and nothing has applied it yet
PENDING = {"STUB_RENDER": "external", "STUB_APP_ON": "bundled",
           "STUB_APP_CONTAINER": "acme-app-1"}
EXTERNAL = {"STUB_RENDER": "external", "STUB_APP_ON": "external",
            "STUB_APP_CONTAINER": "acme-app-1"}


class _Instance(unittest.TestCase):
    def setUp(self):
        self.t = ls.tempdir(self)
        self.inst = ls.stage(self.t, NAMED, with_compose=True)
        self.binp = ls.make_bin(self.t, no_sleep=True)
        (self.binp / "curl").write_text("#!/bin/sh\nexit 0\n")
        (self.binp / "curl").chmod(0o755)
        self.log = self.t / "log"
        self.dump = self.t / "live.sql"
        self.dump.write_text(DUMP)

    def _ledger(self, version="18"):
        d = self.inst / "data" / "postgres"
        d.mkdir(parents=True)
        (d / "PG_VERSION").write_text(version + "\n")
        return d

    def _run(self, cmd, state, **knobs):
        r = ls.bash(f'bash "{self.inst}/{cmd} </dev/null',
                    env=ls.run_env(self.binp, self.log, **{
                        "HOME": self.t, "OIKONOME_ASSUME_YES": 1,
                        "STUB_USERS": 2, "STUB_DUMP_FILE": self.dump,
                        "STUB_PG_CONTAINER": "acme-postgres-1",
                        **state, **knobs}))
        return r, (self.log.read_text() if self.log.exists() else "")


class UninstallTests(_Instance):
    def test_the_only_copy_of_the_ledger_is_never_removed_as_external(self):
        for state in (IGNORED, PENDING, {"STUB_RENDER": "bundled"}):
            with self.subTest(state=state):
                if not (self.inst / "data").exists():
                    self._ledger()
                r, log = self._run('uninstall.sh"', state)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertTrue((self.inst / "data/postgres/PG_VERSION").exists())
                self.assertIn("COMPOSE_FILE", r.stdout)
                self.assertNotIn("compose down", log)

    def test_a_bundled_ledger_left_beside_an_external_one_stops_it(self):
        d = self._ledger()
        r, _log = self._run('uninstall.sh"', EXTERNAL)
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertTrue(d.exists())
        self.assertIn(str(d), r.stdout)

    def test_an_external_instance_still_uninstalls(self):
        (self.inst / "data" / "postgres").mkdir(parents=True)
        r, _log = self._run('uninstall.sh"', EXTERNAL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.inst.exists())
        self.assertIn("NOT deleted: the database ledger", r.stdout)

    def test_deleting_an_old_data_folder_keeps_the_external_ones_env(self):
        """A folder left from before the move to the external database can
        be deleted at the end. The saved docker/.env opens the external
        one, which stays: its passwords and master key must stay too."""
        old = self.t / "olddata"
        old.mkdir()
        (old / "PG_VERSION").write_text("18\n")
        envf = self.inst / "docker" / ".env"
        envf.write_text(NAMED + f"OIKONOME_DATA_DIR={old}\n")
        # setsid: no terminal, so the answer comes from stdin
        r = ls.bash(f'echo delete-data | setsid -w bash '
                    f'"{self.inst}/uninstall.sh"',
                    env=ls.run_env(self.binp, self.log, HOME=self.t,
                                   OIKONOME_ASSUME_YES=1, **EXTERNAL))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(old.exists(), r.stdout)
        kept = list(self.t.rglob("*.docker.env"))
        self.assertEqual(len(kept), 1, r.stdout)
        self.assertIn(KEY, kept[0].read_text())
        self.assertIn(str(kept[0]), r.stdout)

    def test_the_line_taken_out_lets_it_go_on(self):
        self._ledger()
        envf = self.inst / "docker" / ".env"
        envf.write_text("".join(
            ln for ln in NAMED.splitlines(True) if "COMPOSE_FILE" not in ln))
        r, _log = self._run('uninstall.sh"', IGNORED)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("external server", r.stdout)


class ResetAndRestoreTests(_Instance):
    def test_a_reset_deletes_nothing_while_the_two_disagree(self):
        d = self._ledger()
        for state in (IGNORED, PENDING, MISMATCH):
            with self.subTest(state=state):
                r, log = self._run('oikonome.sh" reset', state)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertTrue((d / "PG_VERSION").exists())
                self.assertTrue((self.inst / "docker" / ".env").exists())
                self.assertNotIn("DROP DATABASE", log)
                self.assertNotIn("--release-links", log)

    def _restore(self, state):
        (self.inst / "backups" / "oikonome-old.sql.gz").write_bytes(
            gzip.compress(("RESTORED\n" + DUMP).encode()))
        return self._run('oikonome.sh" restore oikonome-old.sql.gz', state)

    def test_a_restore_goes_into_the_database_in_use(self):
        self._ledger()
        r, log = self._restore(IGNORED)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('DROP DATABASE IF EXISTS "oikonome"', log)
        self.assertIn("RESTORED", log)
        self.assertNotIn("compose run", log)

    def test_a_restore_drops_nothing_when_compose_would_reach_another(self):
        for state in (PENDING, MISMATCH):
            r, log = self._restore(state)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertNotIn("DROP DATABASE", log)
            self.assertNotIn("compose stop", log)


class BackupTests(_Instance):
    def _dumped_by(self, state):
        self.log.unlink(missing_ok=True)
        r, log = self._run('oikonome.sh" backup', state)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return [ln for ln in log.splitlines()
                if "pg_dump" in ln and "ARGS" in ln][0]

    def test_the_database_in_use_is_the_one_dumped(self):
        self.assertIn("compose exec -T postgres pg_dump",
                      self._dumped_by(IGNORED))
        self.assertIn("ARGS: exec acme-postgres-1 pg_dump",
                      self._dumped_by(PENDING))
        for state in (EXTERNAL, MISMATCH):
            self.assertIn("compose run", self._dumped_by(state))


class InstallTests(_Instance):
    def setUp(self):
        super().setUp()
        shutil.copy(ls.ROOT / "install.sh", self.inst / "install.sh")
        for f, body in (("pg-major-migrate.sh", "echo REACHED; exit 1"),
                        ("gen-version-history.sh", "exit 0")):
            (self.inst / "scripts" / f).write_text(f"#!/bin/sh\n{body}\n")

    def test_a_first_install_is_not_started_on_the_other_database(self):
        r, log = self._run('install.sh"', {"STUB_RENDER": "bundled"},
                           STUB_PG_CONTAINER="")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("REACHED", r.stdout)
        self.assertNotIn("compose up", log)
        self.assertIn("COMPOSE_FILE", r.stdout)

    def test_an_instance_in_this_state_keeps_running_and_is_told(self):
        self._ledger()
        r, _log = self._run('install.sh"', IGNORED)
        self.assertIn("REACHED", r.stdout, r.stderr)
        self.assertIn("bundled database", r.stdout)

    def test_a_new_postgres_major_is_not_started_on_the_old_folder(self):
        self._ledger("12")
        r, log = self._run('install.sh"', IGNORED)
        # the major upgrade gets to it first, and nothing starts when that
        # fails (the stand-in for it does)
        self.assertIn("REACHED", r.stdout, r.stderr)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("compose up", log)

    def test_an_external_instance_is_not_moved_to_the_bundled_database(self):
        for cmd in ('oikonome.sh" upgrade', 'oikonome.sh" llm on',
                    'oikonome.sh" https a.example.test', 'install.sh"'):
            self.log.unlink(missing_ok=True)
            r, log = self._run(cmd, MISMATCH)
            self.assertNotEqual(r.returncode, 0, cmd + r.stdout)
            self.assertNotIn("REACHED", r.stdout, cmd)
            self.assertNotIn("compose up", log, cmd)
            if "oikonome.sh" in cmd:
                self.assertEqual(
                    (self.inst / "docker" / ".env").read_text(), NAMED)

    def _boot_unit(self, state, **knobs):
        # under Podman; Docker restarts its containers by itself
        if not (self.binp / "podman").exists():
            (self.binp / "docker").rename(self.binp / "podman")
        for tool in ("systemctl", "loginctl"):
            (self.binp / tool).write_text("#!/bin/sh\nexit 0\n")
            (self.binp / tool).chmod(0o755)
        r, _log = self._run('oikonome.sh" start-at-boot', state,
                            XDG_CONFIG_HOME=self.t / "cfg", **knobs)
        units = list((self.t / "cfg").rglob("oikonome-acme.service"))
        for u in units:
            u.unlink()
        return r, bool(units)

    def test_the_boot_unit_never_brings_up_the_other_database(self):
        # a unit has no COMPOSE_FILE in its environment
        r, made = self._boot_unit(MISMATCH)
        self.assertFalse(made, r.stdout)
        r, made = self._boot_unit(
            MISMATCH, COMPOSE_FILE="compose.yaml:compose.external-db.yaml")
        self.assertFalse(made, r.stdout)
        self.assertIn("at boot", r.stdout)
        for state in (IGNORED, EXTERNAL):
            r, made = self._boot_unit(state)
            self.assertTrue(made, r.stdout + r.stderr)

    def test_a_deliberate_switch_and_an_external_install_go_ahead(self):
        for state in (PENDING, EXTERNAL, {"STUB_RENDER": "external"}):
            r, _log = self._run('install.sh"', state)
            self.assertIn("REACHED", r.stdout, r.stderr)

    def test_the_upgrade_snapshot_is_of_the_database_in_use(self):
        self._ledger()
        self._run('oikonome.sh" upgrade', PENDING)
        self.assertEqual(
            len(list((self.inst / "backups").glob("oikonome-pre-upgrade-*"))), 1)
        self.assertIn("ARGS: exec -i acme-postgres-1 pg_dump",
                      self.log.read_text())


if __name__ == "__main__":
    unittest.main()
