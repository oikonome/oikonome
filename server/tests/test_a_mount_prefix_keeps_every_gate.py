"""Mounted under a path prefix, every gate still names the door the router
serves.

The router takes the prefix off before it matches a route. A gate that read
the path with the prefix still on would match none of its own lists, so an
owner-only door would open to a member, a door that must stay reachable
before a second factor is enrolled would be shut, and a widget could not
read its one payload.
"""

import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.auth import invites
from oikonome.db import tenancy

from .util import _ensure_db

PW = "correct-horse-battery"


class _Mounted(unittest.TestCase):
    PREFIX = "/money"

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.owner, self.email = self._client(), self._address()
        r = self.owner.post(self.PREFIX + "/api/signup", data={
            "email": self.email, "password": PW})
        self.assertEqual(r.status_code, 200, r.text)

    def _client(self):
        return TestClient(self.app, root_path=self.PREFIX)

    def _address(self):
        return f"mnt-{uuid.uuid4().hex[:8]}@example.dev"

    def _member(self):
        email = self._address()
        conn = tenancy.control_connect()
        try:
            o = conn.execute("SELECT id, tenant_id FROM users WHERE email=%s",
                             (self.email,)).fetchone()
            token = invites.create(conn, o["tenant_id"], o["id"],
                                   role="member", label=email)["token"]
            invites.claim(conn, token, email, PW)
        finally:
            conn.close()
        c = self._client()
        r = c.post(self.PREFIX + "/api/login", data={"email": email,
                                                     "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def test_a_member_cannot_replace_the_households_aggregator_keys(self):
        member = self._member()
        for method, door in (("POST", "/api/accounts/plaid/keys"),
                             ("POST", "/api/accounts/mx/keys"),
                             ("DELETE", "/api/accounts/plaid/keys"),
                             ("DELETE", "/api/accounts/mx/keys")):
            with self.subTest(door=door, method=method):
                r = member.request(method, self.PREFIX + door, json={"password": PW})
                self.assertEqual(r.status_code, 403, r.text)
                self.assertIn("owner", r.text)

    def test_an_upload_gets_an_uploads_size_limit(self):
        # a multipart form anywhere but an upload door gets a form's
        # ceiling, so a file behind a prefix was refused at a few MB
        from oikonome.web import security
        r = self.owner.post(
            self.PREFIX + "/api/import",
            files={"file": ("big.csv", b"a,b\n" * 650_000, "text/csv")})
        self.assertNotEqual(r.status_code, 413, r.text)
        scope = {"type": "http", "app": self.app,
                 "path": self.PREFIX + "/api/import",
                 "root_path": self.PREFIX}
        self.assertTrue(security._accepts_upload(scope))
        scope["path"] = self.PREFIX + "/api/login"
        self.assertFalse(security._accepts_upload(scope))

    def test_a_newline_after_the_path_opens_no_door(self):
        # the router's "$" matches before a final newline
        member = self._member()
        for door in ("/settings/email", "/api/accounts/simplefin",
                     "/accounts/simplefin", "/api/settings/smtp-test"):
            with self.subTest(door=door):
                r = member.post(self.PREFIX + door + "%0A", json={"token": ""})
                self.assertEqual(r.status_code, 404, r.text)
        self.assertEqual(
            self.owner.get(self.PREFIX + "/api/me%0A").status_code, 404)

    def test_an_account_without_a_factor_can_still_enrol_one(self):
        with mock.patch.dict(os.environ, {"OIKONOME_HOSTED": "1"}):
            r = self.owner.post(self.PREFIX + "/api/totp/enroll",
                                data={"password": PW})
            self.assertEqual(r.status_code, 200, r.text)

    def test_a_households_figures_are_never_cached(self):
        r = self.owner.get(self.PREFIX + "/api/me")
        self.assertEqual(r.headers.get("cache-control"), "no-store")

    def test_an_api_refusal_is_json_and_a_page_goes_to_this_sign_in(self):
        anon = self._client()
        r = anon.get(self.PREFIX + "/api/me", follow_redirects=False)
        self.assertEqual(r.status_code, 401, r.text)
        self.assertIn("detail", r.json())
        r = anon.get(self.PREFIX + "/api/no-such-door",
                     follow_redirects=False)
        self.assertEqual(r.status_code, 404)
        self.assertIn("detail", r.json())
        r = anon.get(self.PREFIX + "/doctor", follow_redirects=False)
        self.assertEqual(r.status_code, 303, r.text)
        self.assertEqual(r.headers["location"], self.PREFIX + "/login")

    def test_an_api_request_is_timed(self):
        from oikonome.web import reqmetrics
        with mock.patch.object(reqmetrics, "record") as rec:
            self.owner.get(self.PREFIX + "/api/me")
        rec.assert_called_once()


class AtTheRoot(_Mounted):
    PREFIX = ""


if __name__ == "__main__":
    unittest.main()
