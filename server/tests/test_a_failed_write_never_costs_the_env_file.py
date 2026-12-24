"""docker/.env holds the only copy of the master key and the database
passwords, and several commands rewrite it. A write that fails part-way (a
full disk) must leave the file exactly as it was and say so.

A file-size limit stands in for the full disk: every write past it fails the
same way, with an error the writing program sees.
"""

import re
import subprocess
import unittest

from . import lifecycle_stub as ls
from .test_reset_and_uninstall_keep_the_master_key import (
    KEY, _stage_installer)

FULL = "trap '' XFSZ; ulimit -f 1; "
ENV = ("COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
       + "".join(f"# a note the operator keeps, line {i}\n" for i in range(90))
       + f"OIKONOME_MASTER_KEY={KEY}\nCOMPOSE_PROFILES=llm\n"
       "OIKONOME_LLM_MODEL=qwen2.5:7b\n")


class EnvFileTests(unittest.TestCase):

    def _manager(self, cmd, prefix=FULL):
        t = ls.tempdir(self)
        inst = ls.stage(t, ENV)
        binp = ls.make_bin(t, no_sleep=True)
        r = ls.bash(f'{prefix}bash "{inst}/oikonome.sh" {cmd}',
                    env=ls.run_env(binp, "/dev/null"))
        return r, inst

    def test_a_setting_that_cannot_be_written_changes_nothing(self):
        for cmd in ("llm off", "https off", "llm on"):
            with self.subTest(cmd=cmd):
                r, inst = self._manager(cmd)
                self.assertEqual((inst / "docker/.env").read_text(), ENV)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("unchanged", r.stdout)
                self.assertEqual([p.name for p in (inst / "docker").iterdir()
                                  if p.name.startswith(".env.")], [])

    def test_a_setting_is_written_when_there_is_room(self):
        r, inst = self._manager("llm off", prefix="")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((inst / "docker/.env").read_text(), re.sub(
            r"(COMPOSE_PROFILES|OIKONOME_LLM_MODEL)=.*\n", "", ENV))
        self.assertEqual((inst / "docker/.env").stat().st_mode & 0o777, 0o600)

    def _installer(self, env_text, prefix=FULL, **extra):
        t = ls.tempdir(self)
        inst, binp = _stage_installer(t, env_text=env_text)
        env = ls.run_env(binp, "/dev/null", OIKONOME_ASSUME_YES=1, **extra)
        r = subprocess.run(
            ["bash", "-c", f'{prefix}bash "{inst}/install.sh"'],
            env=env, capture_output=True, text=True,
            stdin=subprocess.DEVNULL)
        return r, inst

    def test_the_installer_keeps_the_file_too(self):
        r, inst = self._installer(ENV)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unchanged", r.stdout)
        self.assertEqual((inst / "docker/.env").read_text(), ENV)

    def test_a_first_install_leaves_no_half_written_file(self):
        # one left behind would be read as an existing configuration by the
        # next run, which would then fill the gaps with new secrets
        r, inst = self._installer(None)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("STOP-HERE", r.stdout)
        self.assertEqual([p.name for p in (inst / "docker").iterdir()],
                         [".env.example"])

    def test_a_reset_whose_reinstall_fails_keeps_the_old_settings(self):
        t = ls.tempdir(self)
        inst = ls.stage(t, ENV)
        (inst / "install.sh").write_text("#!/bin/sh\nexit 1\n")
        r = ls.bash(f'bash "{inst}/oikonome.sh" reset',
                    env=ls.run_env(ls.make_bin(t), "/dev/null",
                                   OIKONOME_ASSUME_YES=1))
        self.assertNotEqual(r.returncode, 0)
        kept = list((inst / "docker").glob(".env.before-reset*"))
        self.assertEqual([p.read_text() for p in kept], [ENV])
        self.assertIn(kept[0].name, r.stdout)


if __name__ == "__main__":
    unittest.main()
