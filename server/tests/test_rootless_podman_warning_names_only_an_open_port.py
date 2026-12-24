"""The rootless Podman warning speaks of the plain port only while it is open.

Turning HTTPS on binds the app port to this machine. A warning that still
says the port is reachable from the network sends the operator looking for a
hole that is closed, and teaches them to skip the warning when it is true.
"""

import pathlib
import re
import subprocess
import unittest

SCRIPT = (pathlib.Path(__file__).resolve().parents[2] / "oikonome.sh"
          ).read_text()


def _function(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}$", SCRIPT, re.M | re.S)[0]


def _said(domain: str, bind: str) -> str:
    script = "\n".join([
        "engine_is_rootless_podman() { return 0; }",
        'warn() { echo "$1"; }', "app_port() { echo 8042; }",
        'env_get() { case $1 in OIKONOME_DOMAIN) echo "$D";; '
        'OIKONOME_BIND_ADDRESS) echo "$B";; esac; }',
        _function("plain_port_open"), _function("warn_rootless_podman"),
        "warn_rootless_podman"])
    return subprocess.run(["bash", "-c", script], text=True, check=True,
                          capture_output=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", "D": domain,
                               "B": bind}).stdout


class RootlessWarningTests(unittest.TestCase):
    def test_an_open_port_is_named(self):
        for bind in ("", "0.0.0.0"):
            self.assertIn("still reachable from the LAN",
                          _said("money.example.com", bind))

    def test_a_closed_port_is_not(self):
        out = _said("money.example.com", "127.0.0.1")
        self.assertIn("cannot see real client addresses", out)
        self.assertNotIn("still reachable", out)

    def test_without_https_there_is_nothing_to_forge(self):
        self.assertNotIn("still reachable", _said("", ""))


if __name__ == "__main__":
    unittest.main()
