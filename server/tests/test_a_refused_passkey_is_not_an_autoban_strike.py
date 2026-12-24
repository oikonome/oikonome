"""A passkey turned away on the sign-in door is logged, never counted as a
strike toward an auto-ban.

The sign-in door is unauthenticated and allows a wide per-address budget
(a whole household behind one address can sign in from it). The refusal
line exists so an operator can see WHY a key was refused; when an app
build's signing key is missing from the trusted list, every person on that
build is refused on every try. Counted as strikes, those tries would ban
the shared address of a family that did nothing wrong, and a stranger could
spend a victim's address's strikes with junk assertions sent from it.
"""
import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.web import security

from .util import _ensure_db

PUB = "198.51.100.23"    # a documentation-range address, treated as public


class RefusedPasskeyIsNotAStrikeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = mock.patch.dict(os.environ, {
            "OIKONOME_DEV": "1", "OIKONOME_HOSTED": "1",
            "OIKONOME_AUTOBAN": "1", "OIKONOME_TRUSTED_PROXIES": ""})
        cls._env.start()
        _ensure_db()
        import oikonome.web.app as appmod
        cls.appmod = appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)

    @classmethod
    def tearDownClass(cls):
        cls._env.stop()

    def setUp(self):
        security._limiter._hits.clear()
        security._limiter._blocks.clear()
        for p in (mock.patch.object(security, "_redis_limiter", False),
                  mock.patch.object(security, "_bannable", lambda ip: True),
                  mock.patch.object(security, "current_ip", lambda: PUB),
                  mock.patch.object(security, "client_ip",
                                    lambda request: PUB)):
            p.start()
            self.addCleanup(p.stop)

    def _refused_sign_in(self, error):
        lo = self.client.post("/api/login/passkey/options", json={}).json()
        with mock.patch("oikonome.auth.passkeys.login_verify",
                        side_effect=error):
            r = self.client.post("/api/login/passkey", json={
                "challenge_id": lo["challenge_id"],
                "credential": {"id": "bm9wZQ"}})
        self.assertEqual(r.status_code, 401, r.text)

    def test_refusals_past_the_strike_threshold_ban_nobody(self):
        errors = [ValueError("unknown_passkey"),
                  RuntimeError('Unexpected client data origin '
                               '"android:apk-key-hash:AAAA", expected one of '
                               "['https://app.example']")]
        with mock.patch.object(security, "record_strike",
                               wraps=security.record_strike) as strikes, \
             self.assertLogs("oikonome.security", level="WARNING") as logs:
            for i in range(security._STRIKE_MAX + 5):
                self._refused_sign_in(errors[i % 2])
        refused = [m for m in logs.output if "event=passkey_refused" in m]
        self.assertEqual(len(refused), security._STRIKE_MAX + 5)
        self.assertEqual(strikes.call_count, 0)
        self.assertFalse(any("event=autoban" in m or "event=auth_fail" in m
                             or "event=strike" in m for m in logs.output),
                         logs.output)
        self.assertIsNone(security.blocked_seconds(PUB))
        # and the address is still let in
        r = self.client.post("/api/login/passkey/options", json={})
        self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main()
