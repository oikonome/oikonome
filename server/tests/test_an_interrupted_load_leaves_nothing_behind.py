"""A restore interrupted while its dump loads must not leave some of the old
data in place, with its old sessions still good. The load is one
transaction, committed only after the dump was read to its end and everyone
was signed out, and an interruption says what is left: an empty database, and
the snapshot of the one it replaced."""

import gzip
import unittest

from . import lifecycle_stub as ls
from .test_restore_and_reset_drop_only_the_named_database import _restore

# the stand-in database: a load is interrupted once it has read everything
INTERRUPT = ('case "$*" in *"psql -U postgres -d oikonome -q -v '
             'ON_ERROR_STOP=1"*)\n'
             '  cat > /dev/null; kill -{sig} "$(cat "$STUB_LOG.pid")"; '
             'exit 130 ;; esac\n')


class LoadTests(unittest.TestCase):

    def test_the_load_is_one_transaction_that_ends_after_the_sign_out(self):
        r, log = _restore(self, healthy=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        load = log.split("LOAD-BEGIN")[1].split("LOAD-END")[0]
        self.assertTrue(load.lstrip().startswith("BEGIN;"))
        self.assertTrue(load.rstrip().endswith("COMMIT;"))
        self.assertLess(load.index("DELETE FROM public.sessions"),
                        load.rindex("COMMIT;"))

    def _run(self, dump: bytes, engine="", **knobs):
        t = ls.tempdir(self)
        inst = ls.stage(t, "COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n")
        (inst / "backups/oikonome-old.sql.gz").write_bytes(dump)
        live = t / "live.sql"
        live.write_text("CREATE TABLE live (x int);\n" * 80)
        binp = ls.make_bin(t, no_sleep=True, curl_fails=True)
        d = binp / "docker"
        d.write_text(d.read_text().replace("#!/bin/sh\n",
                                           "#!/bin/sh\n" + engine, 1))
        log = t / "log"
        r = ls.bash(f'echo $$ > "{log}.pid"; exec bash "{inst}/oikonome.sh" '
                    'restore oikonome-old.sql.gz',
                    env=ls.run_env(binp, log, OIKONOME_ASSUME_YES=1,
                                   STUB_USERS=2, STUB_DUMP_FILE=live, **knobs))
        return r, log.read_text(), inst

    def test_an_interruption_says_the_database_is_empty_and_what_to_do(self):
        dump = gzip.compress(b"CREATE TABLE t (x int);\n" * 80)
        for sig, rc in (("INT", 130), ("TERM", 143), ("HUP", 129)):
            with self.subTest(sig=sig):
                r, log, inst = self._run(dump, INTERRUPT.format(sig=sig))
                self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
                self.assertIn("database is EMPTY", r.stdout)
                self.assertIn("restore oikonome-old.sql.gz", r.stdout)
                snap, = inst.glob("backups/oikonome-pre-restore-*")
                self.assertIn(f"restore {snap.name}", r.stdout)
                # whatever still ran in the database container is ended
                self.assertEqual(log.count("DROPSQL"), 2)
                self.assertNotIn("ARGS: compose up -d\n", log)
                self.assertNotIn("Restore complete", r.stdout)

    def test_an_undone_restore_is_not_emptied_by_a_late_interruption(self):
        # the snapshot is back and the app is starting: an interruption now
        # must not drop what was just put back
        dump = gzip.compress(b"CREATE TABLE t (x int);\n" * 80)
        r, log, _inst = self._run(
            dump, 'case "$*" in\n'
            '  "compose up -d") kill -INT "$(cat "$STUB_LOG.pid")"; exit 130 ;;\n'
            '  *"psql -U postgres -d oikonome -q -v ON_ERROR_STOP=1"*)\n'
            '    [ -e "$STUB_LOG.once" ] || { cat > /dev/null; '
            ': > "$STUB_LOG.once"; exit 3; } ;; esac\n')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CREATE TABLE live", log)
        self.assertGreater(log.index("CREATE TABLE live"),
                           log.rindex("DROPSQL"))
        self.assertNotIn("EMPTY", r.stdout)


if __name__ == "__main__":
    unittest.main()
