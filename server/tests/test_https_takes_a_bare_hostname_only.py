"""`https <domain>` writes its argument into the proxy's config and into the
base URL every emailed link starts with. A pasted address is reduced to its
hostname, and anything else is refused before a line is written."""

import unittest

from . import lifecycle_stub as ls

ENV = "COMPOSE_PROJECT_NAME=acme\n"


class HttpsArgumentTests(unittest.TestCase):

    def _https(self, arg):
        t = ls.tempdir(self)
        inst = ls.stage(t, ENV)
        r = ls.bash(f'bash "{inst}/oikonome.sh" https "$ARG"',
                    env=ls.run_env(ls.make_bin(t, no_sleep=True), t / "log",
                                   ARG=arg))
        return r, inst

    def test_a_pasted_address_is_reduced_to_its_hostname(self):
        for arg in ("https://fin.example.test", "http://fin.example.test/",
                    "HTTPS://fin.example.test/", "fin.example.test/",
                    "fin.example.test"):
            with self.subTest(arg=arg):
                r, inst = self._https(arg)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                env = (inst / "docker/.env").read_text().splitlines()
                self.assertIn("OIKONOME_BASE_URL=https://fin.example.test", env)
                self.assertIn("OIKONOME_DOMAIN=fin.example.test", env)
                self.assertIn("\nfin.example.test {", "\n"
                              + (inst / "docker/Caddyfile").read_text())

    def test_anything_else_is_refused_and_nothing_is_written(self):
        for arg in ("fin.example.test/app", "fin.example.test:8443",
                    "a.example.test b.example.test", "x.test {", "localhost",
                    "https://", "-x.example.test", "*.example.test",
                    "ftp://fin.example.test", "fin.example.test?a=1",
                    ".example.test", "fin..example.test"):
            with self.subTest(arg=arg):
                r, inst = self._https(arg)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("real hostname", r.stdout)
                self.assertEqual((inst / "docker/.env").read_text(), ENV)
                self.assertFalse((inst / "docker/Caddyfile").exists())


if __name__ == "__main__":
    unittest.main()
