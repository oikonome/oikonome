"""`./oikonome.sh https off` must undo what `https <domain>` pinned.

Turning HTTPS on writes three things into docker/.env: the domain, a base
URL of https://<domain>, and (when the operator had none) a trusted-proxy
range covering the container network so the app believes Caddy's
X-Forwarded-* headers. Turning it off must clear more than the domain, or
the app keeps building every emailed link (password reset, invites, the
daily email's buttons) against an https host nothing serves any more, and
keeps believing forwarded headers from the container network with no proxy
in front — where a client connecting straight to the app port can claim any
address or scheme it likes.

The real function is lifted out of the script and run against a scratch
.env with the engine calls stubbed.
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from . import lifecycle_stub as ls

ROOT = Path(__file__).resolve().parents[2]


def _run_https_off(env_text: str) -> dict[str, str]:
    """Run the real script from a scratch install folder whose prereq check
    is stubbed to a no-op engine, so nothing touches a container."""
    with tempfile.TemporaryDirectory() as d:
        inst = Path(d)
        (inst / "docker").mkdir()
        (inst / "scripts").mkdir()
        shutil.copy(ROOT / "oikonome.sh", inst / "oikonome.sh")
        shutil.copy(ROOT / "scripts" / "version-stamp.sh",
                    inst / "scripts" / "version-stamp.sh")
        for name in ("env-file.sh", "maint-lock.sh"):
            shutil.copy(ROOT / "scripts" / name, inst / "scripts" / name)
        (inst / "scripts" / "check-prereqs.sh").write_text(
            "require_prereqs() { COMPOSE=true; ENGINE=true; }\n")
        envf = inst / "docker" / ".env"
        envf.write_text(env_text)
        r = subprocess.run(["bash", str(inst / "oikonome.sh"), "https", "off"],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        out = {}
        for line in envf.read_text().splitlines():
            k, _, v = line.partition("=")
            out[k] = v
        return out


class HttpsOffTests(unittest.TestCase):
    def test_off_drops_the_base_url_and_proxy_trust_https_pinned(self):
        env = _run_https_off(
            "COMPOSE_PROFILES=tls\n"
            "OIKONOME_DOMAIN=fin.example.test\n"
            "OIKONOME_BASE_URL=https://fin.example.test\n"
            "OIKONOME_TRUSTED_PROXIES=10.88.0.0/15,172.16.0.0/12\n")
        self.assertEqual(env.get("OIKONOME_DOMAIN", ""), "")
        self.assertEqual(env.get("OIKONOME_BASE_URL", ""), "",
                         "base URL still points at the https domain")
        self.assertEqual(env.get("OIKONOME_TRUSTED_PROXIES", ""), "",
                         "container network still trusted with no proxy")

    def test_off_keeps_values_the_operator_set_themselves(self):
        env = _run_https_off(
            "COMPOSE_PROFILES=tls,llm\n"
            "OIKONOME_DOMAIN=fin.example.test\n"
            "OIKONOME_BASE_URL=https://money.example.test\n"
            "OIKONOME_TRUSTED_PROXIES=192.0.2.10/32\n")
        self.assertEqual(env["OIKONOME_BASE_URL"], "https://money.example.test")
        self.assertEqual(env["OIKONOME_TRUSTED_PROXIES"], "192.0.2.10/32")
        self.assertEqual(env["COMPOSE_PROFILES"], "llm")


class HttpsTrustsTheNetworkTheProxyIsOnTests(unittest.TestCase):
    """The engine picks the compose network's range, and on a host with many
    stacks it falls outside the usual ones. The proxy's address must be
    trusted there too, or cookies are not Secure and every visitor shares
    the proxy's address."""

    USUAL = "10.88.0.0/15,172.16.0.0/12"

    def _https(self, arg, inst=None, env_text="", **knobs):
        t = ls.tempdir(self)
        if inst is None:
            inst = ls.stage(t, "COMPOSE_PROJECT_NAME=acme\n" + env_text)
        binp = ls.make_bin(t, no_sleep=True)
        (binp / "curl").write_text("#!/bin/sh\nexit 0\n")
        (binp / "curl").chmod(0o755)
        log = t / "log"
        r = ls.bash(f'bash "{inst}/oikonome.sh" https {arg}',
                    env=ls.run_env(binp, log, **knobs))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = ls.bash(f'. "{ROOT}/scripts/env-file.sh"; dotenv_get '
                      f'"{inst}/docker/.env" OIKONOME_TRUSTED_PROXIES')
        return inst, got.stdout.strip(), log.read_text(), r.stdout

    def test_an_unusual_range_is_added_applied_and_cleared_again(self):
        inst, trust, log, _out = self._https(
            "fin.example.test", STUB_SUBNET="192.168.48.0/20")
        self.assertEqual(trust, self.USUAL + ",192.168.48.0/20")
        self.assertIn("ARGS: compose up -d\n", log)
        # the network was recreated on another range: a re-run follows it
        _i, trust, _log, _out = self._https(
            "fin.example.test", inst, STUB_SUBNET="192.168.64.0/20")
        self.assertEqual(trust, self.USUAL + ",192.168.64.0/20")
        _i, trust, _log, _out = self._https("off", inst)
        self.assertEqual(trust, "")

    def test_a_usual_range_changes_nothing(self):
        for net in ("172.16.0.0/16", "172.31.0.0/16", "10.89.3.0/24"):
            _i, trust, log, _out = self._https("fin.example.test",
                                               STUB_SUBNET=net)
            self.assertEqual(trust, self.USUAL, net)
            self.assertNotIn("ARGS: compose up -d\n", log)

    def test_the_operators_own_list_is_left_alone(self):
        inst, trust, _log, _out = self._https(
            "fin.example.test", env_text="OIKONOME_TRUSTED_PROXIES=192.0.2.10\n",
            STUB_SUBNET="192.168.48.0/20")
        self.assertEqual(trust, "192.0.2.10")
        self.assertEqual(self._https("off", inst)[1], "192.0.2.10")

    def test_a_range_that_cannot_be_read_is_said(self):
        _i, trust, _log, out = self._https("fin.example.test")
        self.assertEqual(trust, self.USUAL)
        self.assertIn("OIKONOME_TRUSTED_PROXIES", out)


class HttpsIsDocumentedWithItsDomainTests(unittest.TestCase):
    def test_every_written_out_command_names_a_domain_or_off(self):
        # without one the command only prints how to use it
        text = (ROOT / "docker" / ".env.example").read_text()
        found = re.findall(r"`\./oikonome\.sh https\b([^`]*)`", text)
        self.assertTrue(found)
        self.assertEqual([m for m in found if not m.strip(" #\n")], [])


class HttpsRerunReachesTheRunningProxyTests(unittest.TestCase):
    """Re-running `https <domain>` is how OIKONOME_BEHIND_CLOUDFLARE and a
    refreshed list of edge ranges are applied. The Caddyfile is a bind
    mount, so rewriting it changes nothing about the service and compose
    leaves the proxy running on the config it read at its start."""

    def _https(self, **knobs):
        t = ls.tempdir(self)
        inst = ls.stage(t, "COMPOSE_PROJECT_NAME=acme\n"
                           "OIKONOME_BEHIND_CLOUDFLARE=1\n")
        log = t / "log"
        r = ls.bash(f'bash "{inst}/oikonome.sh" https fin.example.test',
                    env=ls.run_env(ls.make_bin(t), log, **knobs))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Cf-Connecting-Ip",
                      (inst / "docker" / "Caddyfile").read_text())
        self.assertTrue((inst / "install-ran").exists())
        return r, log.read_text()

    RELOAD = "compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile"

    def test_a_running_proxy_is_told_to_read_the_new_config(self):
        _r, log = self._https(STUB_APP_CONTAINER="acme-caddy-1")
        self.assertIn(self.RELOAD, log)
        self.assertNotIn("compose restart caddy", log)

    def test_a_proxy_that_refuses_the_reload_is_restarted(self):
        _r, log = self._https(STUB_APP_CONTAINER="acme-caddy-1",
                              STUB_CADDY_RELOAD_RC=1)
        self.assertIn("compose restart caddy", log)

    def test_a_proxy_started_by_this_run_already_has_it(self):
        _r, log = self._https()
        self.assertNotIn(self.RELOAD, log)


if __name__ == "__main__":
    unittest.main()
