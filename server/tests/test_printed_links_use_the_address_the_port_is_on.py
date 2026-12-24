"""Every link the scripts hand out opens on the address the port is on.

With OIKONOME_BIND_ADDRESS pinned to one host address the app answers there
and nowhere else, so a link on `localhost` or on the machine's first LAN
address is refused. That holds for the password-reset link, the installer's
closing box, and the URL written for a community script. A wildcard bind
keeps both: localhost, and the LAN address for another machine.
"""

import json
import os
import pty
import re
import unittest
from pathlib import Path

from . import lifecycle_stub as ls

ROOT = Path(__file__).resolve().parents[2]
ENV = "COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
PINNED = ENV + "OIKONOME_BIND_ADDRESS=192.0.2.7\n"
LAN = "198.51.100.4"


def _bin(test, t: Path) -> Path:
    binp = ls.make_bin(t)
    (binp / "hostname").write_text(f"#!/bin/sh\necho {LAN}\n")
    (binp / "hostname").chmod(0o755)
    return binp


class ResetPasswordLinkTests(unittest.TestCase):

    def _out(self, env_text: str) -> str:
        t = ls.tempdir(self)
        inst = ls.stage(t, env_text)
        env = ls.run_env(_bin(self, t), t / "log",
                         STUB_APP_CONTAINER="acme-app-1")
        env.pop("OIKONOME_BIND_ADDRESS", None)
        r = ls.bash(f'bash "{inst}/oikonome.sh" reset-password a@example.dev',
                    env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_a_pinned_bind_prints_only_the_address_that_answers(self):
        out = self._out(PINNED)
        self.assertIn("http://192.0.2.7:8999", out)
        self.assertNotIn("localhost", out)
        self.assertNotIn(LAN, out)

    def test_a_wildcard_bind_prints_localhost_and_the_lan_address(self):
        out = self._out(ENV)
        self.assertIn("http://localhost:8999", out)
        self.assertIn(f"http://{LAN}:8999", out)


class ScriptCredentialsTests(unittest.TestCase):

    def _url(self, env_text: str) -> str:
        t = ls.tempdir(self)
        inst = ls.stage(t, env_text)
        (inst / "community-scripts" / "sample").mkdir(parents=True)
        (inst / "community-scripts" / "sample" / "README.md").write_text("x")
        home = t / "scripts-home"
        env = ls.run_env(_bin(self, t), t / "log", HOME=t,
                         OIKONOME_SCRIPTS_DIR=home)
        env.pop("OIKONOME_BIND_ADDRESS", None)
        r = ls.bash(f'bash "{inst}/oikonome.sh" script add sample', env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(
            (home / "sample" / "credentials.json").read_text())["url"]

    def test_the_url_is_the_one_the_port_answers_on(self):
        self.assertEqual(self._url(PINNED), "http://192.0.2.7:8999")
        self.assertEqual(self._url(ENV), "http://localhost:8999")


class InstallerBoxTests(unittest.TestCase):

    def _box(self, probe_host: str, claimed: bool) -> str:
        """The installer's closing box, printed to a terminal (a pty): the
        setup link is withheld anywhere else."""
        src = (ROOT / "install.sh").read_text()
        block = src[src.index("SETUP_TOKEN=$(env_read"):
                    src.index('B "1. The setup wizard')]
        t = ls.tempdir(self)
        binp = _bin(self, t)
        (binp / "curl").write_text(
            "#!/bin/sh\nprintf 'http://x/%s'\n" % ("app/" if claimed
                                                  else "setup"))
        (t / ".env").write_text("OIKONOME_SETUP_TOKEN=tok\n")
        script = (f'. "{ROOT}/scripts/env-file.sh"\ncd "{t}"\n'
                  'env_read() { dotenv_get .env "$1"; }\n'
                  f"PORT=8999\nPROBE_HOST={probe_host}\n" + block)
        env = ls.run_env(binp, t / "log")
        out = b""
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("bash", ["bash", "-c", script], env)
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.close(fd)
        os.waitpid(pid, 0)
        return out.decode()

    def test_a_pinned_bind_prints_only_the_address_that_answers(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                out = self._box("192.0.2.7", claimed)
                self.assertEqual(set(re.findall(r"http://([^:/]+):8999", out)),
                                 {"192.0.2.7"})

    def test_a_wildcard_bind_prints_localhost_and_the_lan_address(self):
        for claimed in (False, True):
            with self.subTest(claimed=claimed):
                out = self._box("localhost", claimed)
                self.assertEqual(set(re.findall(r"http://([^:/]+):8999", out)),
                                 {"localhost", LAN})


class EveryPrintedAddressTests(unittest.TestCase):
    def test_no_script_writes_a_localhost_link_of_its_own(self):
        for name in ("oikonome.sh", "install.sh"):
            code = re.sub(r"(?m)^\s*#.*$", "", (ROOT / name).read_text())
            self.assertNotIn("http://localhost", code, name)


if __name__ == "__main__":
    unittest.main()
