"""The maintenance lock lives on an open descriptor, and a container's
monitor process inherits every descriptor of the command that started it. A
stack started by an upgrade, a restore or `https` would hold the lock for as
long as it runs, and every backup after that would be skipped.

The stand-in engine leaves such a monitor behind on each `up`: a copy of
`sleep` under the monitor's name, holding whatever it was handed.
"""

import gzip
import os
import re
import shutil
import signal
import subprocess
import time
import unittest
import uuid
from pathlib import Path

from . import lifecycle_stub as ls

ROOT = Path(__file__).resolve().parents[2]
LOCK = ".maintenance.lock"

MONITOR = (
    'case " $* " in *" up "*|*" run "*)\n'
    '  setsid "$STUB_BIN/conmon" 60 >/dev/null 2>&1 </dev/null &\n'
    '  echo $! >> "$STUB_LOG.pids" ;; esac\n')


def _free(inst: Path) -> bool:
    return subprocess.run(["flock", "-n", str(inst / LOCK), "true"]
                          ).returncode == 0


@unittest.skipUnless(shutil.which("flock") and Path("/proc/self/fd").exists(),
                     "needs flock and /proc")
class LockTests(unittest.TestCase):

    def _stage(self, env_text="COMPOSE_PROJECT_NAME=acme\n"
                              "OIKONOME_PORT=8999\nCOMPOSE_PROFILES=llm\n"):
        t = ls.tempdir(self)
        inst = ls.stage(t, env_text)
        binp = ls.make_bin(t, no_sleep=True)
        (binp / "curl").write_text("#!/bin/sh\nexit 0\n")
        (binp / "curl").chmod(0o755)
        shutil.copy(shutil.which("sleep"), binp / "conmon")
        d = binp / "docker"
        d.write_text(d.read_text().replace(
            "#!/bin/sh\n", "#!/bin/sh\n" + MONITOR, 1))
        # an installer that starts the stack the way the real one does
        (inst / "install.sh").write_text(
            "#!/usr/bin/env bash\nset -e\n"
            f"{self._installer_guard()}\n"
            "COMPOSE='docker compose'\n$COMPOSE up -d\n")
        filler = "CREATE TABLE t (x int);\n" + "".join(
            f"-- {uuid.uuid4()}\n" for _ in range(200))
        (t / "live.sql").write_text(filler)
        (inst / "backups/oikonome-old.sql.gz").write_bytes(
            gzip.compress(filler.encode()))
        self.addCleanup(self._reap, t / "log.pids")
        env = ls.run_env(binp, t / "log", OIKONOME_MAINT_LOCK_WAIT=1,
                         OIKONOME_ASSUME_YES=1, STUB_USERS=2,
                         STUB_DUMP_FILE=t / "live.sql",
                         STUB_APP_CONTAINER="acme-x-1")
        return t, inst, env

    @staticmethod
    def _installer_guard() -> str:
        """The real installer's own lines that keep the lock from the
        engine (nothing, when it has none)."""
        text = (ROOT / "install.sh").read_text()
        got = re.findall(r'^.*maint-lock\.sh.*$|^maint_\w+$', text, re.M)
        return "\n".join(ln for ln in got if not ln.lstrip().startswith("#"))

    @staticmethod
    def _reap(pids: Path):
        if pids.exists():
            for p in pids.read_text().split():
                try:
                    os.kill(int(p), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_no_command_leaves_the_lock_with_the_stack_it_started(self):
        for cmd in ("install", "restore oikonome-old.sql.gz", "reset",
                    "https fin.example.test", "llm on", "llm off"):
            with self.subTest(cmd=cmd):
                t, inst, env = self._stage()
                r = ls.bash(f'bash "{inst}/oikonome.sh" {cmd}', env=env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue((t / "log.pids").exists(), "nothing started")
                self.assertTrue(_free(inst), "a container holds the lock")

    def test_an_interrupted_restore_still_says_the_app_is_stopped(self):
        # interrupted while a command's output is being thrown away
        t, inst, env = self._stage()
        d = Path(env["STUB_BIN"]) / "docker"
        d.write_text(d.read_text().replace(
            "#!/bin/sh\n", '#!/bin/sh\ncase "$*" in '
            '"compose stop app worker") kill -TERM $PPID; exit 0 ;; '
            '"compose start app worker") exit 1 ;; esac\n', 1))
        r = ls.bash(f'bash "{inst}/oikonome.sh" restore oikonome-old.sql.gz',
                    env=env)
        self.assertEqual(r.returncode, 143, r.stdout + r.stderr)
        self.assertIn("The app and worker are stopped", r.stdout)

    def _hold(self, inst, name, t, program=None):
        """A process of that name holding the lock, like one left behind;
        with `program`, one started from that file through a link."""
        exe = t / name
        shutil.copy(shutil.which("sleep"), t / (program or name))
        if program:
            exe.symlink_to(t / program)
        p = subprocess.Popen(
            ["bash", "-c", f'exec 9>"{inst}/{LOCK}"; flock 9; '
                           f'exec "{exe}" 60'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        for _ in range(100):
            if (Path(f"/proc/{p.pid}/comm").read_text().strip() == name
                    and not _free(inst)):
                return p
            time.sleep(0.05)
        self.fail("the lock was never held")

    def _backup(self, inst, env):
        return subprocess.run(
            ["bash", str(inst / "scripts/backup.sh"), str(inst),
             str(inst / "backups")], env=env, capture_output=True, text=True)

    def test_a_lock_an_older_version_left_with_a_container_is_taken_back(self):
        for what in ("backup", "install"):
            with self.subTest(what=what):
                t, inst, env = self._stage()
                mon = self._hold(inst, "conmon", t)
                r = (self._backup(inst, env) if what == "backup" else
                     ls.bash(f'bash "{inst}/oikonome.sh" install', env=env))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIsNone(mon.poll(), "the container was touched")
                self.assertTrue(_free(inst))

    def test_every_helper_a_container_leaves_running_is_recognised(self):
        # Podman's port forwarder keeps a child that is called just "exe"
        for name, program in (("rootlessport", None), ("exe", "rootlessport"),
                              ("fuse-overlayfs", None)):
            with self.subTest(name=name):
                t, inst, env = self._stage()
                self._hold(inst, name, t, program)
                r = self._backup(inst, env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_some_other_program_called_exe_keeps_the_lock(self):
        t, inst, env = self._stage()
        self._hold(inst, "exe", t, "gunzip")
        self.assertEqual(self._backup(inst, env).returncode, 1)
        self.assertFalse(_free(inst))

    def test_two_backups_that_find_it_so_do_not_run_at_once(self):
        t, inst, env = self._stage()
        self._hold(inst, "conmon", t)
        # each run notes when it starts and ends its dump
        d = Path(env["STUB_BIN"]) / "docker"
        d.write_text(d.read_text().replace(
            "#!/bin/sh\n", '#!/bin/sh\ncase " $* " in *" pg_dump "*) '
            'mkdir "$STUB_LOG.busy" || echo OVERLAP >> "$STUB_LOG"; '
            '/bin/sleep 0.4; rmdir "$STUB_LOG.busy" ;; esac\n', 1))
        env["OIKONOME_MAINT_LOCK_WAIT"] = "20"
        runs = [subprocess.Popen(
            ["bash", str(inst / "scripts/backup.sh"), str(inst),
             str(inst / "backups")], env=env, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True) for _ in range(5)]
        for p in runs:
            err = p.communicate(timeout=60)[1]
            self.assertEqual(p.returncode, 0, err)
        self.assertNotIn("OVERLAP", (t / "log").read_text())

    def test_a_lock_a_running_operation_holds_is_never_taken(self):
        t, inst, env = self._stage()
        self._hold(inst, "gunzip", t)
        r = self._backup(inst, env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("backup skipped", r.stderr)
        self.assertFalse(_free(inst))

    def test_a_skipped_backup_shows_in_status_until_one_succeeds(self):
        t, inst, env = self._stage()
        held = self._hold(inst, "gunzip", t)
        self._backup(inst, env)
        status = f'bash "{inst}/oikonome.sh" status'
        self.assertIn("backup was skipped", ls.bash(status, env=env).stdout)
        held.kill()
        held.wait()
        r = self._backup(inst, env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("backup was skipped",
                         ls.bash(status, env=env).stdout)


if __name__ == "__main__":
    unittest.main()
