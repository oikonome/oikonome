"""A restore stops the app and drops the database; whatever starts the stack
meanwhile runs its migrations on a half-loaded one. `https` and `llm` start
it, so they wait for the maintenance lock like an upgrade does. A model
download can take an hour, and does not hold backups up."""

import fcntl
import unittest

from . import lifecycle_stub as ls

ENV = "COMPOSE_PROJECT_NAME=acme\nCOMPOSE_PROFILES=llm\n"


class MaintenanceLockTests(unittest.TestCase):

    def _run(self, cmd, held, engine_extra=""):
        t = ls.tempdir(self)
        inst = ls.stage(t, ENV)
        binp = ls.make_bin(t, no_sleep=True)
        if engine_extra:
            d = binp / "docker"
            d.write_text(d.read_text().replace(
                "#!/bin/sh\n", "#!/bin/sh\n" + engine_extra, 1))
        lock = open(inst / ".maintenance.lock", "w")
        self.addCleanup(lock.close)
        if held:
            fcntl.flock(lock, fcntl.LOCK_EX)
        r = ls.bash(f'bash "{inst}/oikonome.sh" {cmd}', env=ls.run_env(
            binp, t / "log", OIKONOME_MAINT_LOCK_WAIT=0, INST=inst,
            STUB_APP_CONTAINER="acme-x-1"))
        log = (t / "log").read_text() if (t / "log").exists() else ""
        return r, inst, log

    def test_none_of_them_touches_an_instance_being_restored(self):
        for cmd in ("https fin.example.test", "https off", "llm on",
                    "llm off", "llm vision"):
            with self.subTest(cmd=cmd):
                r, inst, log = self._run(cmd, held=True)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("still running on this instance",
                              r.stdout + r.stderr)
                self.assertNotIn("compose up", log)
                self.assertEqual((inst / "docker/.env").read_text(), ENV)
                self.assertFalse((inst / "install-ran").exists())

    def test_the_download_leaves_the_lock_free_and_the_start_takes_it(self):
        # the stand-in engine notes whether the lock is free as it is called
        probe = (
            'case " $* " in *" ollama pull "*|*" up -d "*)\n'
            '  if flock -n "$INST/.maintenance.lock" true 9>&-; then s=free; '
            'else s=held; fi\n'
            '  echo "LOCK:$s:$*" >> "$STUB_LOG" ;; esac\n')
        for cmd in ("llm on", "llm vision"):
            with self.subTest(cmd=cmd):
                r, _inst, log = self._run(cmd, held=False, engine_extra=probe)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                got = [ln.split(":", 2)[1:] for ln in log.splitlines()
                       if ln.startswith("LOCK:")]
                pulls = [s for s, a in got if "pull" in a]
                ups = [s for s, a in got if "up -d" in a]
                self.assertEqual(pulls, ["free"], log)
                self.assertTrue(ups)
                self.assertEqual(set(ups), {"held"}, log)


if __name__ == "__main__":
    unittest.main()
