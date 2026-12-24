"""The relay can read its accepted keys from a file, and a file that gives
it nothing closes the door.

Keys in a mounted file stay out of the container's environment. The risk in
a file is the mount failing: once the operator has pointed the relay at a
keys file, a file that is missing, unreadable, empty or blank must refuse
every sender — never fall back to the inline list, and never run open. The
inline variable alone keeps working exactly as before.
"""

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

BODY = {"notifications": [{"token": "tok-" + "f" * 20, "platform": "fcm",
                           "event": "alert"}]}


class RelayKeysFromAFileTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from oikonome.relay import app as relay
        cls.relay = relay
        cls.client = TestClient(relay.app)

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.path = Path(self.td.name) / "keys"
        self.relay._owners.clear()
        self.relay._hits.clear()

    def _push(self, env, key=None):
        base = {"OIKONOME_RELAY_KEYS": ""}
        sends = []
        with mock.patch.dict(os.environ, {**base, **env}), \
             self._file_variable_absent_unless(env), \
             mock.patch.object(self.relay.fcm, "available", return_value=True), \
             mock.patch.object(self.relay.fcm, "send",
                               side_effect=lambda *a, **k: (sends.append(a)
                                                            or "ok")):
            r = self.client.post(
                "/v1/push", json=BODY,
                headers={"X-Relay-Key": key} if key is not None else {})
        return r.status_code, len(sends)

    @staticmethod
    @contextlib.contextmanager
    def _file_variable_absent_unless(env):
        """The file variable counts by being present, so a test that does
        not name it must run with it truly absent."""
        if "OIKONOME_RELAY_KEYS_FILE" in env:
            yield
            return
        with mock.patch.dict(os.environ):
            os.environ.pop("OIKONOME_RELAY_KEYS_FILE", None)
            yield

    def _file(self, text):
        self.path.write_text(text)
        return {"OIKONOME_RELAY_KEYS_FILE": str(self.path)}

    def test_a_key_in_the_file_is_accepted_and_others_refused(self):
        env = self._file("file-one\nfile-two\n")
        self.assertEqual(self._push(env, "file-one"), (200, 1))
        self.assertEqual(self._push(env, "nope"), (401, 0))
        self.assertEqual(self._push(env), (401, 0))

    def test_commas_and_newlines_both_separate_keys(self):
        env = self._file("file-one, file-two\n\nfile-three\n")
        for key in ("file-one", "file-two", "file-three"):
            self.relay._owners.clear()
            self.assertEqual(self._push(env, key), (200, 1), key)

    def test_the_file_wins_over_the_inline_list(self):
        env = {**self._file("file-one\n"), "OIKONOME_RELAY_KEYS": "inline-one"}
        self.assertEqual(self._push(env, "file-one"), (200, 1))
        self.assertEqual(self._push(env, "inline-one"), (401, 0))

    def test_a_missing_file_refuses_every_sender(self):
        env = {"OIKONOME_RELAY_KEYS_FILE": str(self.path),
               "OIKONOME_RELAY_KEYS": "inline-one"}
        self.assertEqual(self._push(env), (401, 0))
        self.assertEqual(self._push(env, "inline-one"), (401, 0))
        self.assertEqual(self._push(env, ""), (401, 0))

    def test_a_file_saved_with_a_byte_order_mark_still_matches_its_first_key(self):
        """Editors on some systems save UTF-8 with a leading BOM. The mark
        is not part of the first key, so that key must still be accepted."""
        self.path.write_bytes(b"\xef\xbb\xbffile-one\nfile-two\n")
        env = {"OIKONOME_RELAY_KEYS_FILE": str(self.path)}
        self.assertEqual(self._push(env, "file-one"), (200, 1))
        self.relay._owners.clear()
        self.assertEqual(self._push(env, "file-two"), (200, 1))
        self.assertEqual(self._push(env, "nope"), (401, 0))

    def test_an_unreadable_file_refuses_every_sender(self):
        # a directory where the file should be: what a bind mount whose
        # source was absent leaves behind
        self.path.mkdir()
        env = {"OIKONOME_RELAY_KEYS_FILE": str(self.path),
               "OIKONOME_RELAY_KEYS": "inline-one"}
        self.assertEqual(self._push(env), (401, 0))
        self.assertEqual(self._push(env, "inline-one"), (401, 0))

    def test_a_file_that_is_not_text_refuses_every_sender(self):
        self.path.write_bytes(b"\xff\xfe\x00k")
        env = {"OIKONOME_RELAY_KEYS_FILE": str(self.path)}
        self.assertEqual(self._push(env, "k"), (401, 0))

    def test_an_empty_or_blank_file_refuses_every_sender(self):
        for text in ("", "\n", "  \n\t\n", " , ,\n"):
            env = {**self._file(text), "OIKONOME_RELAY_KEYS": "inline-one"}
            self.assertEqual(self._push(env), (401, 0), repr(text))
            self.assertEqual(self._push(env, ""), (401, 0), repr(text))
            self.assertEqual(self._push(env, "inline-one"), (401, 0),
                             repr(text))

    def test_the_variable_set_to_nothing_refuses_every_sender(self):
        """Present but blank names no file. That is a deployment whose
        value did not render, not a relay that was meant to be open or to
        fall back to the inline keys."""
        for blank in ("", " ", " \t ", "\n"):
            with self.subTest(value=repr(blank)):
                env = {"OIKONOME_RELAY_KEYS_FILE": blank}
                self.assertEqual(self._push(env), (401, 0))
                self.assertEqual(self._push(env, key="anything"), (401, 0))
                inline = {**env, "OIKONOME_RELAY_KEYS": "inline-key"}
                self.assertEqual(self._push(inline, key="inline-key"),
                                 (401, 0))

    def test_the_inline_list_alone_still_works(self):
        env = {"OIKONOME_RELAY_KEYS": "inline-one"}
        self.assertEqual(self._push(env, "inline-one"), (200, 1))
        self.assertEqual(self._push(env), (401, 0))

    def test_no_keys_anywhere_stays_open(self):
        self.assertEqual(self._push({}), (200, 1))

    def test_startup_says_when_the_file_gave_no_key(self):
        env = {**self._file("\n"), "OIKONOME_RELAY_KEYS": "inline-one"}
        with mock.patch.dict(os.environ, env), \
             self.assertLogs("oikonome.relay", level="INFO") as cm, \
             TestClient(self.relay.app):
            pass
        self.assertTrue(any("REFUSED" in line for line in cm.output),
                        cm.output)
        self.assertFalse(any("OPEN" in line for line in cm.output), cm.output)


if __name__ == "__main__":
    unittest.main()
