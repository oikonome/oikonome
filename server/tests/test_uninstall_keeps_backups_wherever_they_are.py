"""An uninstall keeps every backup usable, whichever folder
OIKONOME_BACKUP_DIR put them in: dumps on another disk get the master key
written beside them, dumps in a moved folder inside the install are offered
like the ones in ./backups, and nothing is removed when the key cannot be
saved."""

import unittest

from . import lifecycle_stub as ls
from .test_reset_and_uninstall_keep_the_master_key import KEY

DUMP = "oikonome-20260101-000000.sql.gz"


class UninstallBackupFolderTests(unittest.TestCase):

    def _uninstall(self, setting, dumps, keep="", break_key=False):
        t = ls.tempdir(self)
        inst = ls.stage(t, "COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
                        f"OIKONOME_MASTER_KEY={KEY}\n"
                        f"OIKONOME_BACKUP_DIR={setting.format(t=t)}\n")
        for i, d in enumerate(dumps):
            p = t / d
            p.mkdir(parents=True, exist_ok=True)
            (p / DUMP).write_text(f"dump {i}")
            if break_key:
                p.chmod(0o500)
                self.addCleanup(p.chmod, 0o700)
        home = t / "home"
        home.mkdir()
        # setsid: no terminal, so the answers come from stdin
        r = ls.bash(f'printf "acme\\n{keep}\\n" | setsid -w '
                    f'bash "{inst}/uninstall.sh"',
                    env=ls.run_env(ls.make_bin(t), t / "log", HOME=home))
        return r, t, inst, home

    def _key_files(self, folder):
        return [p for p in folder.rglob("master-key*.env")
                if KEY in p.read_text()]

    def test_backups_on_another_disk_get_the_master_key(self):
        r, t, inst, _ = self._uninstall("{t}/disk/dumps", ["disk/dumps"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(inst.exists())
        self.assertTrue((t / "disk/dumps" / DUMP).exists())
        keys = self._key_files(t / "disk/dumps")
        self.assertEqual(len(keys), 1, r.stdout)
        self.assertEqual(keys[0].stat().st_mode & 0o777, 0o600)
        self.assertIn(str(keys[0]), r.stdout)

    def test_nothing_is_removed_when_that_key_cannot_be_saved(self):
        r, t, inst, _ = self._uninstall("{t}/disk/dumps", ["disk/dumps"],
                                        break_key=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue((inst / "docker/.env").exists())
        self.assertNotIn("down -v", (t / "log").read_text())

    def test_a_moved_folder_inside_the_install_is_offered(self):
        r, t, inst, home = self._uninstall("../dumps", ["install/dumps"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(inst.exists())
        self.assertEqual(len(list(home.rglob(DUMP))), 1, r.stdout)
        self.assertEqual(len(self._key_files(home)), 1)

    def test_both_folders_are_kept_and_neither_replaces_the_other(self):
        r, t, inst, home = self._uninstall(
            "../dumps", ["install/backups", "install/dumps"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p.read_text() for p in home.rglob(DUMP)),
                         ["dump 0", "dump 1"])

    def test_a_no_still_deletes_them(self):
        r, t, inst, home = self._uninstall("../dumps", ["install/dumps"],
                                           keep="n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(home.rglob(DUMP)), [])


if __name__ == "__main__":
    unittest.main()
