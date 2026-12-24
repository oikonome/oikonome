"""A passkey the server turns away leaves one security line with the reason.

The person sees a single plain sentence whatever went wrong, so the reason
has to reach the operator: an app build whose signing origin is not on the
trusted list refuses everyone on that build, and looks exactly like one
person picking the wrong key unless the line says which it was."""
import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from .util import _ensure_db


class RefusedPasskeySaysWhyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._hosted = os.environ.get("OIKONOME_HOSTED")
        os.environ["OIKONOME_DEV"] = "1"
        os.environ["OIKONOME_HOSTED"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.client = TestClient(appmod.app)

    @classmethod
    def tearDownClass(cls):
        if cls._hosted is None:
            os.environ.pop("OIKONOME_HOSTED", None)
        else:
            os.environ["OIKONOME_HOSTED"] = cls._hosted

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()

    def _refuse(self, **patch):
        lo = self.client.post("/api/login/passkey/options", json={}).json()
        with self.assertLogs("oikonome.security", level="WARNING") as logs:
            if patch:
                with mock.patch("oikonome.auth.passkeys.login_verify", **patch):
                    r = self.client.post("/api/login/passkey", json={
                        "challenge_id": lo["challenge_id"],
                        "credential": {"id": "bm9wZQ"}})
            else:
                r = self.client.post("/api/login/passkey", json={
                    "challenge_id": lo["challenge_id"],
                    "credential": {"id": "bm9wZQ"}})
        self.assertEqual(r.status_code, 401)
        lines = [m for m in logs.output if "event=passkey_refused" in m]
        self.assertEqual(len(lines), 1, logs.output)
        return lines[0]

    def test_a_key_the_server_has_never_seen_is_named_as_that(self):
        line = self._refuse()
        self.assertIn("route=login_passkey", line)
        self.assertIn("kind=ValueError", line)
        self.assertIn("why=unknown_passkey", line)

    def test_an_untrusted_app_origin_is_shown_whole(self):
        origin = "android:apk-key-hash:" + "A1b2-C3d4_" * 4 + "xyz"
        line = self._refuse(side_effect=RuntimeError(
            f'Unexpected client data origin "{origin}", expected one of '
            "['https://app.example']"))
        self.assertIn("kind=RuntimeError", line)
        # the presented origin survives the field cap and the scrubbing
        self.assertIn(origin, line)

    def test_the_reason_cannot_add_a_second_record(self):
        line = self._refuse(side_effect=RuntimeError(
            "x event=autoban ip=203.0.113.9\noikonome-security event=autoban"))
        self.assertEqual(line.count("event="), 1)
        self.assertNotIn("\n", line)


if __name__ == "__main__":
    unittest.main()
