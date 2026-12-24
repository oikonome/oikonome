"""The operator's instructions for OIKONOME_ANDROID_CERT_SHA256 lead to a
value the server keeps.

The setting accepts only colon-hex SHA-256 fingerprints and silently drops
anything else. When a store rotates its signing key, the operator finds the
missing key as an `android:apk-key-hash:<base64url>` origin in the
security log; pasted as it stands, or replaced by a short package hash code
some device tools print, the value is dropped and every passkey sign-in on
that build keeps failing with nothing saying why. The doc gives a converter
from the log's origin, and this test runs the converter it gives.
"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from oikonome.auth import passkeys

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / "docker" / ".env.example"


def _converter() -> str:
    """The one-line converter the .env.example gives, comment marks off."""
    text = ENV_EXAMPLE.read_text()
    m = re.search(r"(?m)^#\s+(python3 -c \"[^\n]*\") '?android:apk-key-hash:",
                  text)
    if m is None:
        raise AssertionError("no log-origin converter in .env.example")
    return m.group(1)


class AndroidSigningKeyDocs(unittest.TestCase):

    def test_the_origin_from_the_log_converts_to_a_kept_fingerprint(self):
        # an invented certificate digest
        fingerprint = ":".join(f"{(i * 37 + 11) % 256:02X}" for i in range(32))
        with mock.patch.dict(os.environ,
                             {"OIKONOME_ANDROID_CERT_SHA256": fingerprint}):
            origin = passkeys.android_app_origins()[0]
        cmd = _converter().replace("python3", sys.executable, 1)
        out = subprocess.run(f"{cmd} '{origin}'", shell=True, check=True,
                             capture_output=True, text=True).stdout.strip()
        self.assertEqual(out, fingerprint)
        with mock.patch.dict(os.environ,
                             {"OIKONOME_ANDROID_CERT_SHA256": out}):
            self.assertEqual(passkeys.android_app_origins(), [origin])


if __name__ == "__main__":
    unittest.main()
