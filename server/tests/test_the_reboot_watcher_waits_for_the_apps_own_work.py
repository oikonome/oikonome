"""The host's reboot watcher does not reboot under the app's own work.

The maintenance reboot is asked for by the worker, which defers while a
restore, a folder import, a bank link or a half-sent email is under way.
The watcher then waits out a minute's grace before rebooting, and a restore
or a bank link started in that minute would be cut. So after the grace the
watcher also asks the app — its ops:busy key in Redis, read from inside the
worker container — and reboots only on a clear "nothing". A worker or Redis
that cannot answer counts as busy, and no password is ever handed to a
command line.

The checker the installer writes is extracted and run against stand-in
docker, systemctl, wall and sleep commands.
"""

import os
import pathlib
import subprocess
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts" / "install-host-reboot-watcher.sh"
START = "cat > /usr/local/bin/oikonome-reboot-check <<SCRIPT"


def _checker_source(uid: int) -> str:
    """The checker exactly as the installer writes it, with the container
    uid baked in the way the install does."""
    lines = INSTALLER.read_text().splitlines()
    i = lines.index(START)
    j = lines.index("SCRIPT", i + 1)
    body = "\n".join(lines[i + 1:j])
    return subprocess.run(
        ["sh", "-c", f"UID_C={uid}\ncat <<SCRIPT\n{body}\nSCRIPT\n"],
        check=True, capture_output=True, text=True).stdout


class TheRebootWatcherWaitsForTheAppsOwnWork(unittest.TestCase):

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        base = pathlib.Path(self.td.name)
        self.root = base / "oikonome"
        for d in ("ops-cmd", "ops-state", "docker"):
            (self.root / d).mkdir(parents=True)
        # a password the stack holds, which no command line may carry
        self.pw = "invented-redis-pass-7c1e"
        (self.root / "docker" / ".env").write_text(
            f"REDIS_PASSWORD={self.pw}\n")
        self.bin = base / "bin"
        self.bin.mkdir()
        self.log = base / "calls.log"
        self.checker = base / "oikonome-reboot-check"
        self.checker.write_text(_checker_source(os.getuid()))
        self.checker.chmod(0o755)
        self._stub("wall", "")
        self._stub("sleep", "")
        self._stub("systemctl", 'echo "systemctl $*" >> "$CALLS"')
        # docker compose: `version` answers, `exec` prints what the test
        # put in FAKE_BUSY, or fails when FAKE_EXEC_FAILS is set
        self._stub("docker", "\n".join([
            'echo "docker $*" >> "$CALLS"',
            '[ "$1 $2" = "compose version" ] && exit 0',
            'if [ "$1 $2" = "compose exec" ]; then',
            '  [ -n "${FAKE_EXEC_FAILS:-}" ] && exit 1',
            '  printf "%s\\n" "${FAKE_BUSY:-}"; exit 0',
            'fi',
            'exit 1']))

    def _stub(self, name, body):
        p = self.bin / name
        p.write_text(f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)

    def _run(self, **env):
        (self.root / "ops-cmd" / "reboot-requested").write_text(
            str(time.time()))
        full = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                    CALLS=str(self.log), **env)
        r = subprocess.run([str(self.checker), str(self.root)], env=full,
                           capture_output=True, text=True, timeout=60)
        calls = self.log.read_text() if self.log.exists() else ""
        return r, calls

    def test_work_the_app_reports_after_the_grace_stops_the_reboot(self):
        r, calls = self._run(FAKE_BUSY="restore")
        self.assertNotIn("systemctl reboot", calls, r.stdout)
        self.assertIn("the app is busy (restore)", r.stdout)
        # refused, not suppressed: the next night's ask is not held off
        self.assertFalse(
            (self.root / "ops-state" / ".last-console-reboot").exists())

    def test_nothing_reported_reboots(self):
        r, calls = self._run(FAKE_BUSY="")
        self.assertIn("systemctl reboot", calls, r.stdout + r.stderr)

    def test_an_app_that_cannot_answer_counts_as_busy(self):
        r, calls = self._run(FAKE_EXEC_FAILS="1")
        self.assertNotIn("systemctl reboot", calls, r.stdout)
        self.assertIn("cannot say whether it is busy", r.stdout)

    def test_the_app_is_asked_from_its_worker_with_no_password(self):
        _r, calls = self._run(FAKE_BUSY="")
        execs = [c for c in calls.splitlines()
                 if c.startswith("docker compose exec")]
        self.assertEqual(len(execs), 1, calls)
        self.assertIn("exec -T worker python", execs[0])
        # the question (several lines) follows on the same call
        self.assertIn('get("ops:busy")', calls)
        self.assertNotIn(self.pw, calls)

    def test_no_compose_at_all_counts_as_busy(self):
        (self.bin / "docker").unlink()
        # nothing on PATH but the stand-ins and the basic tools
        tools = self.bin
        for t in ("stat", "rm", "date", "mkdir", "cat", "tr", "grep",
                  "sed", "head", "cut", "kill"):
            for d in ("/usr/bin", "/bin"):
                if os.path.exists(f"{d}/{t}") and not (tools / t).exists():
                    (tools / t).symlink_to(f"{d}/{t}")
        (self.root / "ops-cmd" / "reboot-requested").write_text("x")
        env = dict(os.environ, PATH=str(tools), CALLS=str(self.log))
        r = subprocess.run(["/bin/sh", str(self.checker), str(self.root)],
                           env=env, capture_output=True, text=True,
                           timeout=60)
        calls = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn("systemctl reboot", calls, r.stdout + r.stderr)
        self.assertIn("no compose", r.stdout)


if __name__ == "__main__":
    unittest.main()
