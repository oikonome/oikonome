"""With `https <domain>` on, the app believes forwarded addresses from the
container network, and a client that connects to the plain app port can
arrive from inside that network (every IPv6 one does under Docker) and claim
any address it likes. Turning HTTPS on therefore moves the plain port to
this machine only. An instance already on HTTPS keeps its port as it is and
is told, since someone may be using it by its LAN address."""

import unittest

from . import lifecycle_stub as ls

ON = ("COMPOSE_PROJECT_NAME=acme\nOIKONOME_PORT=8999\n"
      "OIKONOME_DOMAIN=fin.example.test\nCOMPOSE_PROFILES=tls\n")


class PlainPortTests(unittest.TestCase):

    def _run(self, cmd, env_text="COMPOSE_PROJECT_NAME=acme\n", inst=None,
             **extra):
        t = ls.tempdir(self)
        inst = inst or ls.stage(t, env_text)
        binp = ls.make_bin(t, no_sleep=True)
        (binp / "curl").write_text("#!/bin/sh\nexit 0\n")
        (binp / "curl").chmod(0o755)
        env = ls.run_env(binp, t / "log", STUB_SUBNET="172.18.0.0/16")
        env.pop("OIKONOME_BIND_ADDRESS", None)
        env.update(extra)
        r = ls.bash(f'bash "{inst}/oikonome.sh" {cmd}', env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        bind = ls.bash(f'. "{inst}/scripts/env-file.sh"; dotenv_get '
                       f'"{inst}/docker/.env" OIKONOME_BIND_ADDRESS')
        return inst, bind.stdout.strip(), r.stdout

    def test_turning_https_on_closes_the_port_and_says_how_to_undo_it(self):
        inst, bind, out = self._run("https fin.example.test")
        self.assertEqual(bind, "127.0.0.1")
        self.assertIn("OIKONOME_BIND_ADDRESS=0.0.0.0", out)
        # a re-run, for another domain, is still the same instance
        _i, bind, _out = self._run("https money.example.test", inst=inst)
        self.assertEqual(bind, "127.0.0.1")
        _i, bind, out = self._run("https off", inst=inst)
        self.assertEqual(bind, "")
        self.assertIn("on this machine only until", out)

    def test_an_instance_already_on_https_is_only_warned(self):
        for cmd in ("https fin.example.test", "status", "install"):
            with self.subTest(cmd=cmd):
                _i, bind, out = self._run(cmd, ON)
                self.assertEqual(bind, "")
                self.assertIn("still open", out)

    def test_an_address_the_operator_chose_is_kept(self):
        for own in ("0.0.0.0", "192.0.2.7"):
            with self.subTest(own=own):
                inst, bind, out = self._run(
                    "https fin.example.test",
                    f"COMPOSE_PROJECT_NAME=acme\nOIKONOME_BIND_ADDRESS={own}\n")
                self.assertEqual(bind, own)
                self.assertIn("still open", out)
                self.assertEqual(self._run("https off", inst=inst)[1], own)

    def test_a_loopback_the_operator_chose_survives_off(self):
        inst, _b, out = self._run(
            "https fin.example.test",
            "COMPOSE_PROJECT_NAME=acme\nOIKONOME_BIND_ADDRESS=127.0.0.1\n")
        self.assertNotIn("still open", out)
        self.assertEqual(self._run("https off", inst=inst)[1], "127.0.0.1")

    def test_an_exported_address_is_the_one_in_force(self):
        _i, bind, out = self._run("https fin.example.test",
                                  OIKONOME_BIND_ADDRESS="0.0.0.0")
        self.assertEqual(bind, "")
        self.assertIn("still open", out)

    def test_off_says_nothing_of_a_port_it_did_not_close(self):
        _i, _b, out = self._run("https off", ON)
        self.assertNotIn("on this machine only", out)

    def test_plain_http_is_not_warned(self):
        _i, _b, out = self._run("status")
        self.assertNotIn("still open", out)


if __name__ == "__main__":
    unittest.main()
